'use strict';
(() => {
  const names = {
    jobResumeUpload:'接续上传', jobBatch:'提交批量操作', jobAnalyze:'提交相似图片分析', jobPause:'暂停任务',
    jobResume:'继续任务', jobSkip:'跳过当前项', jobRetry:'重新提交任务',
    jobStop:'停止任务', jobClear:'清除相似图片报告', jobDefer:'加入待处理'
  };
  Object.assign(window.jobLabels,names);
  const states={running:'处理中',paused:'已暂停',done:'已完成',stopped:'已停止',blocked:'等待处理'};
  const read=async (d,scope='')=>{
    const result=await request('/api/jobs'+(scope?'?report='+scope:''));
    if(result.owner!==d.user?.id)throw Error('账号已变化，请刷新页面');
    return result;
  };
  window.submitFileOperation=async (d,mode,form)=>{
    const kind=mode==='purgeAll'?'purge':mode;
    const pending=form.pendingJob;
    const details=n=>{
      const parent=form.restoreOriginal||n.photo?n.parent:form.parent;
      return {id:n.id,rev:n.rev,parent,parentRev:form.snapshot[parent]?.rev||0}
    };
    const first=details(form.items[0]);
    if(!pending&&form.items.length===1&&mode!=='purgeAll'){
      const payload={action:kind,id:first.id,rev:first.rev,plan:form.plan};
      if(['rename','move','copy','restore'].includes(kind))payload.name=form.name;
      if(['move','copy','restore'].includes(kind))Object.assign(payload,first);
      const file=form.items[0];
      const detail=mode==='rename'?file.name+' → '+form.name:payload.name||file.name;
      const result=await d.run(payload,form,{detail});
      if(d.form!==form)return;
      d.unselect();
      if(result.lostAlbums)d.feedback('已恢复，部分相册已删除',result.lostAlbums+' 个相册关联无法恢复');
      return
    }
    const intent=pending?{
      action:'jobRetry',id:pending.id,rev:pending.rev,node:first.id,nodeRev:first.rev,
      name:form.name,parent:first.parent,parentRev:first.parentRev
    }:{action:'jobBatch',kind,items:form.items.map(details)};
    const {id}=await send({...intent,confirm:true},form);
    // For short jobs present the result immediately. Execution never depends
    // on these reads. A lost response can safely replay the same request.
    let job;
    try {
      for(let i=0;i<10;i++){
        if(i)await new Promise(resolve=>setTimeout(resolve,100));
        job=(await read(d)).jobs.find(x=>x.id===id);
        if(job?.state!=='running')break;
      }
    } catch {job=null}
    const refreshed=await d.refresh();
    if(d.form!==form)return;
    d.unselect();
    if(!refreshed)return;
    if(job?.state==='done'){
      d.feedback(labels[kind]+'已完成',job.done+' 项'+(job.skipped?'，跳过 '+job.skipped+' 项':'')+(job.lost?'，有 '+job.lost+' 个相册关联已失效':''));
    }else if(job?.state==='blocked'){
      d.error='已完成 '+job.done+' 项，'+job.name+' 需要处理。'+job.error+' · 请进入“任务与记录 › 文件任务”';
    }else{
      d.feedback('批量任务已提交','请在“任务与记录 › 文件任务”查看进度和结果')
    }
  };

  // This view reads status and sends explicit commands. Unmounting it never
  // changes a job. A filter switch invalidates late responses from the old view.
  window.FileTasks={
    props:{drive:Object,scope:String,uploadsOnly:Boolean},
    data:()=>({jobs:[],groups:[],issues:[],busy:false,refreshing:false,error:'',poll:null,seq:0,loaded:false,states}),
    computed:{
      d(){return this.drive},
      photos(){return this.scope==='photos'},
      job(){return this.jobs.find(x=>x.kind==='similar'&&x.photos===this.photos)},
      finishing(){
        return !this.scope&&this.d.pending.some(t=>t.delegated&&!this.d.running[t.id]&&!t.error&&
          t.received===t.size&&['uploading','importing','ready'].includes(t.status))
      },
      finished(){return ['done','stopped'].includes(this.job?.state)},
      images(){
        return this.d.s.nodes.filter(f=>!f.folder&&!f.trash&&(f.photo||(!this.photos&&/\.(jpe?g|png|bmp|gif|webp)$/i.test(f.name))))
      },
      reports(){
        return this.groups.map(group=>group.map(([id,version])=>{
          const f=this.d.map[id];
          return f?.current===version&&!f.trash&&(!this.photos||f.photo)?f:null;
        }).filter(Boolean)).filter(g=>g.length>1)
      }
    },
    watch:{
      scope(){this.loaded=false;this.groups=[];this.issues=[];this.jobs=[];this.sync()},
      'd.s'(){if(!this.busy&&!this.refreshing)this.sync()}
    },
    mounted(){this.sync()},
    beforeUnmount(){this.seq++;clearTimeout(this.poll)},
    methods:{
      status(job){return job.held?'等待后台分析恢复':this.states[job.state]},
      async refreshList(){
        if(this.refreshing||this.busy)return;
        this.refreshing=true;this.error='';
        try{
          await this.sync();
          if(!this.error&&this.$el.isConnected)this.d.feedback(this.scope?'分析进度已刷新':'任务已刷新')
        }finally{this.refreshing=false}
      },
      async sync(){
        if(this.busy)return;
        clearTimeout(this.poll);
        const seq=++this.seq;
        try{
          const data=await read(this.d,this.scope);
          if(seq!==this.seq)return;
          const changed=!this.scope&&this.jobs.some(j=>j.kind!=='similar'&&j.state==='running'&&
            data.jobs.some(current=>current.id===j.id&&current.state!=='running'));
          this.jobs=data.jobs;this.groups=data.groups;this.issues=data.issues;this.loaded=true;
          // Refresh counts and history after a long batch, without changing a
          // dialog or a selection the user is already reviewing.
          if(changed&&!this.d.mode&&!this.d.busy&&!this.d.selection.length&&!this.d.processing){
            await this.d.refresh();if(seq!==this.seq)return;
          }
          if(this.finishing||(!this.uploadsOnly&&(this.scope?this.job?.state==='running':this.jobs.some(j=>j.state==='running')))){
            this.poll=setTimeout(async()=>{
              if(this.finishing&&!this.d.mode&&!this.d.busy&&!this.d.processing&&!this.d.selection.length){
                await this.d.refresh();
              }
              if(seq===this.seq)this.sync()
            },1300)
          }
        }catch(e){if(seq===this.seq)this.error=e.message}
      },
      async act(action,j=this.job){
        if(this.busy)return;
        this.busy=true;this.error='';clearTimeout(this.poll);
        const seq=++this.seq;
        try{
          await send({action,id:j?.id,rev:j?.rev,photos:this.photos,node:j?.node});
          if(seq!==this.seq)return;
          if(action==='jobClear'){this.groups=[];this.issues=[]}
          this.d.feedback(action==='jobAnalyze'?'已提交相似图片分析':names[action]+'已完成');
          await this.d.refresh();
        }catch(e){this.error=e.message}
        finally{this.busy=false;if(seq===this.seq)await this.sync()}
      },
      async review(job){
        if(this.busy)return;
        this.busy=true;this.error='';
        try{
          if(!await this.d.refresh())return;
          const f=this.d.map[job.node];
          if(!f||(['restore','purge'].includes(job.kind)?f.trash!==f.id:!!f.trash)){
            this.error='原项目不在此前的位置，请跳过这一项或停止剩余操作。';
            return
          }
          this.d.open(job.kind,f);
          Object.assign(this.d.form,{name:job.name,parent:job.parent,pendingJob:job});
          if(f.rev!==job.nodeRev)this.d.modalError='原项目已经变化，请核对当前项目和影响范围后重新确认。'
        }finally{this.busy=false}
      },
      openReport(job){
        this.d.goSection('library',job.photos?'reports':'similar');
      }
    },
    template:`
      <section v-if="scope" class="panel card stack">
        <div class="line-between"><h2>相似图片</h2><small>{{images.length}} 张候选图片</small></div>
        <p class="muted">按明暗变化和平均颜色分组，可能有误差。提交后即使关闭网页，服务端也会继续计算。同一范围保留一份报告，重新分析会替换原报告。不会自动删除或合并文件。</p>
        <p v-if="job" role="status">{{status(job)}} · 已分析 {{job.done}} / {{job.total}} 张 · 跳过 {{job.skipped}} 张 · {{d.stamp(job.updated)}}</p>
        <div class="actions">
          <button v-if="!job||finished" :disabled="!images.length||!loaded||busy" @click="act('jobAnalyze')">{{job?'重新分析':'分析相似图片'}}</button>
          <button v-if="job?.state==='running'" :disabled="busy" @click="act('jobPause')">暂停分析</button>
          <button v-if="job?.state==='paused'" :disabled="busy" @click="act('jobResume')">继续分析</button>
          <button v-if="job&&!finished" :disabled="busy" @click="act('jobStop')">停止分析</button>
          <button v-if="job?.state==='done'&&issues.length" :disabled="busy" @click="act('jobRetry')">重试失败项</button>
          <button v-if="finished" :disabled="busy" @click="act('jobClear')">清除分组</button>
          <button class="link" :disabled="busy||refreshing" @click="refreshList">{{refreshing?'正在刷新…':'刷新分析进度'}}</button>
          <span v-if="finished">找到 {{reports.length}} 组</span>
        </div>
        <p v-if="error" class="error" role="alert">{{error}}</p>
        <details v-if="issues.length"><summary>查看 {{issues.length}} 张失败原因</summary><p v-for="msg in issues">{{msg}}</p></details>
        <div v-for="(group,i) in reports" :key="group[0].id"><h3>第 {{i+1}} 组 · {{group.length}} 张</h3>
          <div v-for="f in group" :key="f.id" class="lib-row"><img :src="d.url(f.current,true)" loading="lazy" alt=""><div class="flex1">{{f.name}}<small>{{d.pathOf(f.parent)}} · {{d.bytes(f.size)}}</small></div>
            <button @click="d.enter(f)">预览</button><button class="link" @click="d.locate(f)">打开所在位置</button></div>
        </div>
      </section>
      <section v-else-if="!uploadsOnly" class="panel card stack">
        <div class="line-between"><h2>后台文件任务</h2><button class="link" :disabled="busy||refreshing" @click="refreshList">{{refreshing?'正在刷新…':'刷新任务'}}</button></div>
        <p class="muted">关闭页面后继续处理。跳过或停止只影响尚未完成的项目。批量操作保留最近 20 条结果，文件列表可手动刷新。</p>
        <p v-if="error" class="error" role="alert">{{error}}</p>
        <p v-if="!jobs.length&&!error" class="muted" role="status">{{loaded?'暂时没有批量操作或相似图片分析任务':'正在读取任务…'}}</p>
        <div v-for="j in jobs" :key="j.id" class="task-row">
          <div class="line-between">
            <b>{{j.kind==='similar'?(j.photos?'照片空间':'全部空间')+' · 相似图片':d.labels[j.kind]}} · {{status(j)}}</b>
            <small>{{d.stamp(j.updated)}}</small>
          </div>
          <span>已完成 {{j.done}} / {{j.total}} 项 · 跳过 {{j.skipped}} 项</span>
          <p v-if="j.lost" class="notice">有 {{j.lost}} 个相册关联无法恢复。</p>
          <p v-if="j.error" class="notice">{{j.name}} · {{j.error}}</p>
          <div class="actions">
            <button v-if="j.kind==='similar'" @click="openReport(j)">查看相似图片</button>
            <button v-if="j.state==='running'" :disabled="busy" @click="act('jobPause',j)">暂停任务</button>
            <button v-if="j.state==='paused'" :disabled="busy" @click="act('jobResume',j)">继续任务</button>
            <template v-if="j.state==='blocked'">
              <button class="btn primary" :disabled="busy" @click="review(j)">处理冲突</button>
              <button :disabled="busy" @click="act('jobSkip',j)">跳过此项并继续</button>
            </template>
            <button v-if="!['done','stopped'].includes(j.state)" :disabled="busy" @click="act('jobStop',j)">停止剩余任务</button>
          </div>
        </div>
      </section>`
  };
})();
