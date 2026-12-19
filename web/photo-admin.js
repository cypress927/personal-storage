(() => {
  'use strict';
  const fields = {
    meta: ['拍摄信息','读取拍摄时间、设备、画面尺寸和视频时长。媒体库优先使用手动时间。'],
    geo: ['地理位置','读取原件内的 GPS 坐标，结合离线地名估算位置。媒体库优先使用手动位置。'],
    visual: ['以图搜图','建立图片和视频的视觉索引。相同画面和相似画面无需模型，匹配相似内容还需开启语义搜索。'],
    faces: ['人脸','在同一账号内按相似度归组。可在照片和视频详情中纠正或忽略。','faces'],
    scenes: ['场景与物体','根据画面添加候选标签，同一项可以有多个标签。','clip'],
    semantic: ['语义搜索','用中文描述画面查找照片和视频。搜索和分析都需要中文图文模型。','clip'],
    speech: ['视频语音','在本机将视频中的语音转为可搜索的文字。仅支持 30 分钟以内的视频，转写可能有误。'],
    thumbs: ['缩略图','按需生成预览，不保留缩略图文件。关闭后仍可打开原件。']
  };
  const kinds=Object.keys(fields).filter(k=>k!=='thumbs');
  const packs={faces:'人脸模型',clip:'中文图文模型'};
  window.adminDestinations['媒体索引']=[...Object.values(fields).map(([name])=>name),'视频采样间隔','视频工具','媒体分析模型',...Object.values(packs)];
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
  function mediaStatuses(item){
    const info=item.photo||item.media;
    const labels={ready:'已完成',pending:'待分析',error:'分析失败',failed:'分析失败',off:'已关闭'};
    const rows=kinds.filter(k=>k!=='speech'||info.video).map(k=>({
      name:fields[k][0],status:labels[info.index[k]],error:info.errors[k]
    }));
    if(item.engine==='ocr')rows.push({name:'画面文字',status:labels[item.index],error:item.indexError});
    return rows
  }
  function summarize(state) {
    const counts=Object.fromEntries(kinds.map(k=>[k,{ready:0,pending:0,error:0}]));
    const seen=new Set();
    let ready=0,pending=0,failed=0;
    for (const n of state.nodes||[]) {
      const info=n.photo||n.media;
      if (!info||n.trash||seen.has(info.source)) continue;
      seen.add(info.source);
      for (const k of kinds) {
        const status=info.index[k];
        if (status==='off') continue;
        counts[k][status]++;
        if (status==='pending') pending++;
        else if (status==='ready') ready++;
        else if (status==='error') failed++;
      }
    }
    return {counts,failed,ready,pending};
  }

  window.PhotoQueueMixin={
    data:()=>({statusTimer:null,statusError:''}),
    methods:{mediaStatuses},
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
        <div class="line-between"><h2>媒体分析</h2>
          <small>已完成 {{summary.ready}} · 待处理 {{summary.pending}} · 失败 {{summary.failed}}</small>
        </div>
        <p class="muted">文件空间和媒体空间的图片与视频由主机后台分析。相同内容按每类索引计一项，仅在回收站的内容恢复后再处理。</p>
        <div v-if="drive.statusError||assets.error" class="notice">{{drive.statusError||assets.error}}</div>
        <p class="notice" v-if="drive.photoMissing.length">等待安装或修复{{drive.photoMissing.map(k=>packs[k]).join('、')}}。{{drive.user.admin?'请在媒体索引中管理模型。':'请联系本机管理员。'}}</p>
        <div class="actions">
          <button v-if="drive.user.admin" @click="drive.openSetting({section:'媒体索引'})">媒体索引</button>
          <button :disabled="drive.refreshing" @click="drive.refreshNow()">{{drive.refreshing?'正在刷新…':'刷新分析状态'}}</button>
        </div>
      </section>`
  };

  window.PhotoSettings={
    props:{state:Object,run:Function,refresh:Function},
    emits:['settings'],
    data:()=>({fields,packs,assets,available,busy:false,pendingStep:null,message:'',modelMessage:'',failed:false,prompt:null,modelTimer:null,watchModels:false}),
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
          this.message=this.failed?'未能读取统计，请重试。':'已更新全站媒体索引统计和视频工具状态。';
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
      async setStep(select){
        const visualStep=Number(select.value);
        this.pendingStep=visualStep;
        try{
          await this.update({action:'photoSettings',epoch:this.settings.epoch,visualStep},
            '视频采样间隔已设为 '+visualStep+' 秒，已有索引保持不变');
        }finally{this.pendingStep=null}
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
        <div class="line-between"><h2>媒体索引</h2><small>适用于所有账号 · 每项即时保存</small></div>
        <p class="muted">文件空间与媒体空间使用相同的分析设置。同一账号内相同内容共用结果。关闭后停止生成与匹配，保留已有索引。重建成功后才替换结果。只有关闭后才能单独清除，保留人工标记与纠正。</p>
        <div class="line-between">
          <span class="muted">全站统计 · 已有索引包含历史版本和回收站，待处理和失败只计在用项目。</span>
          <div class="actions">
            <button class="link" :disabled="locked" @click="refreshStats">刷新统计</button>
            <button class="link" @click="$emit('settings','后台索引')">管理暂停与重试</button>
          </div>
        </div>
        <p role="status" class="index-result" :class="failed?'error':'muted'">{{message}}</p>
        <div class="photo-op" data-setting="视频工具">
          <div>
            <strong>视频工具 · {{state.mediaTools.video?'已检测到':'未就绪'}}</strong>
            <small>{{state.mediaTools.video?'视频分析会跳过采样间隔内的部分画面，短暂出现的人物和文字可能漏检。':'缺少工具时无法新增视频分析和生成视频缩略图，仍可保存、下载和标记人物。'}}</small>
            <small>视频画面文字与图片共用文字识别开关。</small>
            <details>
              <summary>如何准备视频与语音工具</summary>
              <p>使用仓库工具菜单 15“校验或安装视频与语音工具”，选择正在使用的网盘程序目录。视频分析需安装视频解码工具。要搜索视频语音，还需安装语音工具和模型。</p>
              <p>手动安装时，在网盘程序旁的 helpers 目录放入 ffmpeg 和 ffprobe。语音转写还需 whisper-cli 和 ggml-base.bin。Windows 下程序文件带 .exe 后缀。</p>
              <p>文字、人物、场景和语义分析共用视觉索引选出的关键帧。未取得视觉索引或关闭以图搜图时，均匀抽取最多 8 帧。语音转写仅支持 30 分钟以内的视频。</p>
              <p>准备后点“刷新统计”，再到“后台索引”重试失败项。</p>
            </details>
          </div>
          <div class="actions"><button class="link" @click="$emit('settings','系统设置','内容搜索')">管理内容搜索</button></div>
        </div>
        <div v-for="([name,tip,pack],key) in fields" :key="key" class="photo-op" :data-setting="name">
          <div>
            <strong>{{name}} · {{settings[key]?'已开启':'已关闭'}}</strong>
            <small>{{tip}}</small>
            <div v-if="key==='visual'">
              <label data-setting="视频采样间隔">视频采样间隔
                <select :value="pendingStep??settings.visualStep" :disabled="locked" :aria-busy="pendingStep!==null" @change="setStep($event.target)">
                  <option :value="1">1 秒（默认）</option>
                  <option :value="2">2 秒</option>
                  <option :value="5">5 秒</option>
                </select>
              </label>
              <small>间隔越短，索引占用越大，越容易找到短镜头。超长视频会自动增大间隔。只影响后续生成的视觉索引，可点“重建”更新已有结果。</small>
            </div>
            <small v-if="state.photoStats[key]">
              {{state.photoStats[key].count}} 条记录 · {{bytes(state.photoStats[key].bytes)}} · 待处理 {{queue.pending[key]||0}} · 失败 {{queue.failed[key]||0}}
              <span v-if="queue.site.all||queue.site[key]"> · 已暂停</span>
            </small>
            <small v-if="pack">{{assets.error?'检查失败':available(key)?'已安装':assets.loaded?'待安装':'正在检查'}} ·
              <button class="link" @click="$emit('settings','媒体索引',packs[pack])">查看{{packs[pack]}}</button>
            </small>
            <small v-if="key==='speech'">{{state.mediaTools.speech?'已检测到语音工具和模型':'语音工具或模型未就绪。开启后可搜索已保存的结果，无法新增转写。'}}</small>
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
        <div class="line-between"><h2>媒体分析模型</h2>
          <button :disabled="locked" @click="modelAction('status')">{{assets.busy?'处理中…':'刷新模型状态'}}</button>
        </div>
        <p class="muted">点击下载后，网盘主机会联网获取固定资源并校验。关闭页面后仍继续，安装不会自动开启分析。图片、视频和查询只在网盘主机处理。</p>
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
          <p v-if="prompt.action==='remove'">移除本机的{{packs[prompt.kind]}}，影响全部账号。保留原件、已有索引和人工标记。再次使用需要重新安装模型。</p>
          <template v-else>
            <p v-if="prompt.action!=='photoRebuild'">将清除所有账号两个空间（包括历史版本和回收站）的{{fields[prompt.kind][0]}}自动分析结果，共 {{state.photoStats[prompt.kind].count}} 条。原件和人工标记会保留。</p>
            <p v-if="prompt.action==='photoRebuild'">服务端对所有账号两个空间的在用内容重新分析，成功后替换对应结果。保留原件和人工修正。仅在回收站中的内容恢复后再处理。</p>
            <p v-else>无法撤销。重新开启后需要再次分析。</p>
            <p v-if="prompt.kind==='visual'">文字、人物、场景和语义索引会保留。若要使用新关键帧更新这些结果，请在视觉索引完成后分别重建。</p>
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
