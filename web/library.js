'use strict';
(()=>{
  const byName=new Intl.Collator('zh-Hans-CN',{numeric:true});
  const props=['drive'],d=function(){return this.drive};
  const live=f=>f&&!f.trash;
  const sum=rows=>rows.reduce((total,f)=>total+f.size,0);
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function exportJSON(name,data){
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    const a=document.createElement('a');a.href=url;a.download=name;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  window.LibraryMixin={
    data:()=>({scopeId:0,ascending:false,queuePaused:false,nextPart:0,problemsOnly:false}),
    computed:{
      usagePercent(){return Math.floor(100*(this.user.used+this.user.reserved)/this.user.quota)},
      quotaWarning(){return this.usagePercent>=(this.prefs.warnAt??90)&&(this.prefs.warnAt??90)>0},
      problems(){return this.pending.filter(t=>this.taskErrors[t.id]||t.error||t.status==='waiting'||this.conflict(t)||t.status==='importing'&&!this.running[t.id])},
      shownPending(){return this.problemsOnly?this.problems:this.pending},
      folderBytes(){
        const sizes={};
        for(const f of this.s.nodes){
          if(f.folder||f.trash)continue;
          for(const p of this.ancestors(f.parent))sizes[p.id]=(sizes[p.id]||0)+f.size+f.history
        }
        return sizes
      },
      duplicates(){
        const map=new Map();
        for(const f of this.s.nodes){
          if(f.trash||f.folder||!f.hash||this.photoTools&&!f.photo)continue;
          const key=f.hash+':'+(f.live?.hash||'');
          if(!map.has(key))map.set(key,[]);
          map.get(key).push(f)
        }
        return [...map.values()].filter(g=>g.length>1).sort((a,b)=>sum(b)-sum(a))
      }
    },
    methods:{
      arrow(key){return this.sortBy===key?(this.ascending?'↑':'↓'):''},
      sortColumn(key){this.ascending=this.sortBy===key?!this.ascending:key==='name';this.sortBy=key},
      compareRows(a,b){
        const size=f=>f.folder?(this.folderBytes[f.id]||0):f.size;
        const type=f=>f.name.includes('.')?f.name.split('.').at(-1):'';
        const cmp=this.sortBy==='name'?byName.compare(a.name,b.name):this.sortBy==='kind'?byName.compare(type(a),type(b)):
          this.sortBy==='size'?size(a)-size(b):(a.trashed_at||a.modified)-(b.trashed_at||b.modified);
        return (cmp||a.id-b.id)*(this.ascending?1:-1)
      },
      isPinned(id){return !!this.prefs.places?.includes(id)},
      async pin(id){
        const remove=this.isPinned(id),items=this.prefs.places||[];
        if(await this.savePrefs({places:remove?items.filter(i=>i!==id):[...items,id]}))
          this.feedback(remove?'已移出常用位置':'已添加常用位置',this.map[id]?.name||'')
      },
      async pace(bytes,id){
        const rate=this.prefs.uploadLimit;
        if(!rate)return;
        this.nextPart=Math.max(performance.now(),this.nextPart)+bytes*1000/(rate*1024);
        const until=this.nextPart;
        while(performance.now()<until&&!this.paused[id]&&this.prefs.uploadLimit===rate)await wait(Math.min(until-performance.now(),150))
      },
      reorder(i,remove=false){
        const [job]=this.queue.splice(i,1);
        if(!remove)this.queue.unshift(job);
        if(!this.queue.length)this.queuePaused=false;
        this.feedback(remove?'已移出排队':'已移至队首',job.file.name)
      },
      queueToggle(){
        this.queuePaused=!this.queuePaused;
        if(!this.queuePaused)this.processQueue();
        this.feedback(this.queuePaused?'已暂停排队，当前上传继续':'已继续排队')
      },
      retryFile(record){
        const f=this.map[record.node];
        if(!f||record.action==='restore'&&f.trash!==f.id||record.action!=='restore'&&f.trash)return;
        this.selection=[f.id];this.open(record.action,f)
      },
      exportTasks(){
        exportJSON('云盘任务明细.json',{time:new Date().toISOString(),uploads:this.s.uploads.map(t=>({...t,issue:this.taskErrors[t.id]||this.conflict(t)||t.error})),
          failures:this.s.failures,queued:this.queue.map(j=>({name:j.file.name,size:j.file.size,issue:j.issue||'',parent:j.parent})),
          pending:this.s.plans,records:this.s.records.map(({action,created,name,count,node,success,message})=>({action,created,name,count,node,success,message,title:labels[action]})),
          failedIndexes:this.indexFailed.map(f=>({name:f.name,error:f.indexError})),recycle:this.s.rule,photoRecycle:this.s.photoRule,
          maintenance:this.s.admin?.ops?.reports});
        this.feedback('已请求下载任务明细')
      }
    },
    watch:{'prefs.uploadLimit'(){this.nextPart=0}}
  };

  window.LibraryPanel={
    props,
    data:()=>({mode:'',items:[],rev:0,prefix:'',suffix:'',find:'',replace:'',number:false,start:1,overrides:{},
      title:'',ruleSpace:'files',enabled:false,days:30,include:false,confirm:false,problem:'',busy:false,request:'',key:''}),
    computed:{
      d,
      changes(){
        const selected=new Set(this.items.map(f=>f.id)),names=new Map();
        const known=new Set(this.d.s.nodes.filter(f=>!f.trash&&!selected.has(f.id)).map(f=>f.parent+'/'+f.name));
        const rows=this.items.map((f,i)=>{
          const pos=f.folder?-1:f.name.lastIndexOf('.');
          const stem=pos>0?f.name.slice(0,pos):f.name,ext=pos>0?f.name.slice(pos):'';
          const n=this.number?String(this.start+i).padStart(3,'0')+'-':'';
          const proposed=this.prefix+n+(this.find?stem.split(this.find).join(this.replace):stem)+this.suffix+ext;
          const name=this.overrides[f.id]??proposed,key=f.parent+'/'+name;
          names.set(key,(names.get(key)||0)+1);
          return {f,name,key}
        });
        return rows.map(x=>{
          const name=x.name;
          const invalid=!name||name.trim()!==name||name==='.'||name==='..'||/[/\\\x00-\x1f\x7f-\x9f]/.test(name)||new TextEncoder().encode(name).length>255;
          return {...x,error:invalid?'名称无效':!x.f.photo&&(known.has(x.key)||names.get(x.key)>1)?'同目录重名':this.d.map[x.f.id]?.rev!==x.f.rev?'项目已变化':''}
        })
      },
      due(){return this.items.filter(f=>f.trashed_at+this.days*86400<=this.d.clock)},
      count(){return this.changes.filter(x=>x.name!==x.f.name).length}
    },
    methods:{
      show(mode,undo,space='files'){
        Object.assign(this.$data,this.$options.data());this.mode=mode;
        if(mode==='rule'){
          const rule=space==='photos'?this.d.s.photoRule:this.d.s.rule;
          Object.assign(this,{ruleSpace:space,days:rule.days,rev:rule.rev,enabled:rule.enabled});
          this.items=this.d.s.nodes.filter(f=>f.id===f.trash&&f.space===space);
        }else if(mode==='rename')this.items=this.d.selection.map(i=>this.d.map[i]);
        else if(mode==='undo'){
          this.items=undo.map(x=>({...this.d.map[x.id],rev:x.rev}));
          this.overrides=Object.fromEntries(undo.map(x=>[x.id,x.name]))
        }
        this.$nextTick(()=>{if(this.mode)openDriveDialog(this.$refs.box)})
      },
      close(){if(!this.busy){this.$refs.box.close();this.items=[];this.mode=''}},
      async save(){
        if(this.busy)return;
        this.busy=true;this.problem='';
        try{
          let payload;
          if(this.mode==='view'){
            const title=this.title.trim();
            if(!title)throw Error('请填写视图名称');
            const views=this.d.prefs.views||[];
            if(views.some(v=>v.title===title))throw Error('视图名称已存在，请换一个名称');
            const view={id:uid(),...this.d.searchRange,title,query:this.d.query,filter:this.d.filter,scope:this.d.scopeId,sort:this.d.sortBy,ascending:this.d.ascending};
            payload={action:'prefs',prefs:{...this.d.prefs,views:[...views,view]},previous:this.d.prefs}
          }else if(this.mode==='rule'){
            payload={action:'recycleRule',space:this.ruleSpace,enabled:this.enabled,days:this.days,include:this.include,rev:this.rev,confirm:this.confirm,items:this.items.map(n=>[n.id,n.rev])}
          }else if(this.mode==='trend')payload={action:'clearTrend'};
          else{
            if(this.changes.some(x=>x.error)||!this.count)throw Error('请先核对名称');
            payload={action:'batchRename',items:this.changes.map(({f,name})=>({id:f.id,rev:f.rev,name}))}
          }
          const request=JSON.stringify(payload);
          if(request!==this.request){this.request=request;this.key=uid()}
          await this.d.run({...payload,key:this.key});
          if(this.mode==='view')this.d.feedback('已保存视图',this.title);
          if(payload.action==='batchRename')this.d.unselect();
          this.busy=false;this.close()
        }catch(e){this.problem=e.message}finally{this.busy=false}
      }
    },
    template:`<dialog ref="box" class="lib-dialog" @cancel.prevent="close">
      <form class="stack" v-if="mode" @submit.prevent="save">
        <h2>{{({rule:d.spaceNames[ruleSpace]+'自动清理规则',view:d.spaceScope==='photos'?'保存智能相册':'保存视图',trend:'清空容量趋势',rename:'批量重命名',undo:'撤销批量重命名'})[mode]}}</h2>
        <template v-if="mode==='view'">
          <label>视图名称<input v-model="title" maxlength="80" required autofocus></label>
          <p>{{d.scopeId?d.pathOf(d.scopeId):d.spaceNames[d.spaceScope]}} · {{d.query}} {{d.summary}}</p>
          <small>保存搜索范围、条件和排序。每次打开都显示最新匹配项，可在“整理与查找”移除。</small>
        </template>
        <template v-else-if="mode==='rule'">
          <label><input type="checkbox" v-model="enabled" @change="confirm=false">自动清理回收站</label>
          <template v-if="enabled">
            <label>保留天数<input type="number" min="1" max="3650" required v-model.number="days" @input="confirm=false"></label>
            <label><input type="checkbox" v-model="include" @change="confirm=false">纳入现有 {{items.length}} 项（未勾选只处理保存规则后移入的内容）</label>
            <p>每小时检查，到期后永久删除整个回收项。包含指定保留版本的项目将跳过。手动恢复会将它移出计划。</p>
            <div class="lib-list" v-if="include"><p class="notice">当前已达到期限 {{due.length}} 项</p><div class="lib-row" v-for="f in items">{{f.name}} · {{d.stamp(f.trashed_at+days*86400)}} 到期</div></div>
            <label class="error"><input type="checkbox" v-model="confirm" required>我已核对清单，允许到期后不可恢复地删除</label>
          </template>
          <p v-else>关闭后，此空间的回收项均保留，直到你主动彻底删除或重新设置规则。</p>
        </template>
        <p v-else-if="mode==='trend'">永久清空已记录的每日用量。若记录开关仍开启，下次采样将从当天重新开始。</p>
        <template v-else>
          <div class="lib-grid" v-if="mode==='rename'" @input="overrides={}">
            <label>前缀<input v-model="prefix"></label><label>后缀（扩展名前）<input v-model="suffix"></label>
            <label>查找<input v-model="find"></label><label>替换为<input v-model="replace"></label>
            <label><input type="checkbox" v-model="number">按选中顺序编号</label>
            <label v-if="number">起始编号<input type="number" min="0" max="99999999" v-model.number="start" required></label>
          </div>
          <p>预览 {{items.length}} 项 · 变更 {{count}} 项。可逐行改名，调整上方规则会重新生成清单。遇到冲突整批不执行。</p>
          <div class="lib-list"><div class="lib-row" v-for="x in changes" :key="x.f.id">
            <div class="lib-old">{{x.f.name}}<small>{{d.pathOf(x.f.parent)}}</small></div>
            <div class="lib-new"><input :aria-label="'新名称 '+x.f.name" :value="x.name" :readonly="mode==='undo'" @input="overrides[x.f.id]=$event.target.value">
            <small class="error" v-if="x.error">{{x.error}}</small></div>
          </div></div>
        </template>
        <p v-if="problem" class="error">{{problem}}</p>
        <footer><button type="button" :disabled="busy" @click="close">取消</button>
        <button class="btn" :class="mode==='trend'?'danger':'primary'" :disabled="busy||(['rename','undo'].includes(mode)&&(!count||changes.some(x=>x.error)))">{{busy?'提交中…':mode==='view'?(d.spaceScope==='photos'?'保存智能相册':'保存视图'):mode==='rule'?'保存规则':mode==='trend'?'清空容量趋势':'确认重命名 '+count+' 项'}}</button></footer>
      </form></dialog>`
  };

  // Small perceptual fingerprints stay in the open view and are never
  // used to merge objects. Compare each picture to its group representative.
  async function fingerprint(d,f,signal){
    if(f.size>32*1024*1024)throw Error('图片超过 32 MiB');
    const res=await fetch(d.url(f.current),{signal,cache:'no-store'});
    if(!res.ok)throw Error('无法读取');
    const bitmap=await createImageBitmap(await res.blob());
    const canvas=document.createElement('canvas');canvas.width=9;canvas.height=8;
    const ctx=canvas.getContext('2d');
    try{
      ctx.fillStyle='#fff';ctx.fillRect(0,0,9,8);ctx.drawImage(bitmap,0,0,9,8)
    }finally{bitmap.close()}
    const pixels=ctx.getImageData(0,0,9,8).data;
    const tone=[0,0,0],bits=[];
    for(let i=0;i<pixels.length;i+=4){
      for(let j=0;j<3;j++)tone[j]+=pixels[i+j]/72;
      if(i%36===32)continue;
      bits.push(pixels[i]+2*pixels[i+1]+pixels[i+2]>pixels[i+4]+2*pixels[i+5]+pixels[i+6]?1:0)
    }
    return {tone,bits}
  }
  function similar(a,b){
    if(a.tone.some((v,i)=>Math.abs(v-b.tone[i])>36))return false;
    let diff=0;
    for(let i=0;i<64;i++)if(a.bits[i]!==b.bits[i]&&++diff>8)return false;
    return true
  }
  window.LibraryPage={
    props,
    data:()=>({controller:null,progress:'',groups:[],issues:[],done:false}),
    computed:{
      d,
      views(){return (this.d.prefs.views||[]).filter(v=>!this.d.photoTools||v.spaceScope==='photos')},
      images(){return this.d.s.nodes.filter(f=>!f.trash&&(!this.d.photoTools||f.photo)&&(f.photo||this.d.kind(f)==='image'))},
      reports(){return this.groups.map(g=>g.items.filter(f=>live(this.d.map[f.id])&&this.d.map[f.id].current===f.current)).filter(g=>g.length>1)},
      duplicatesTotal(){return this.d.duplicates.reduce((s,g)=>s+sum(g)-g[0].size,0)},
    },
    beforeUnmount(){this.controller?.abort()},
    methods:{
      async analyze(){
        const signal=(this.controller=new AbortController()).signal;
        const groups=[],known=new Map(),images=this.images;
        this.groups=[];this.issues=[];this.done=false;
        try{
          for(let i=0;i<images.length;i++){
            if(signal.aborted)return;
            const file=images[i];this.progress='正在比对 '+(i+1)+' / '+images.length;
            try{
              let group=known.get(file.hash);
              if(!group){
                const sig=await fingerprint(this.d,file,signal);
                group=groups.find(g=>similar(g.sig,sig));
                if(!group){group={sig,items:[]};groups.push(group)}
                known.set(file.hash,group)
              }
              group.items.push(file)
            }catch(e){if(!signal.aborted)this.issues.push(file.name+' · '+e.message)}
          }
          if(!signal.aborted){this.groups=groups.filter(g=>g.items.length>1);this.done=true}
        }finally{this.controller=null;this.progress=''}
      },
      clear(){this.controller?.abort();this.groups=[];this.done=false;this.issues=[];this.d.feedback('已停止分析并清除本页分组')},
      restore(v){
        if(v.scope&&!live(this.d.map[v.scope]))return;
        this.d.go('files',v.scope||0);this.d.scopeId=v.scope||0;this.d.restoreRange(v);
        this.d.query=v.query;this.d.filter=v.filter;this.d.sortBy=v.sort;this.d.ascending=v.ascending
      },
      async remove(v){
        if(await this.d.savePrefs({views:this.d.prefs.views.filter(x=>x.id!==v.id)}))this.d.feedback('已移除视图，文件保持原样',v.title)
      }
    },
    template:`<div class="lib-block stack">
      <div v-if="d.photoTools" class="line-between"><h2>照片空间 · {{d.photoTools==='smart'?'智能相册':'重复与相似'}}</h2><button @click="d.go('photos')">返回照片空间</button></div>
      <div class="lib-grid" v-if="d.photoTools!=='reports'">
        <section v-if="!d.photoTools" class="panel card stack"><h2>常用位置</h2><p class="muted">打开文件夹，点击“添加常用位置”即可固定到这里。</p>
          <div class="lib-row" v-for="id in d.prefs.places" :key="id"><button class="link flex1" :disabled="!d.map[id]||!!d.map[id].trash" @click="d.go('files',id)">{{d.map[id]&&!d.map[id].trash?d.pathOf(id):'原位置不可用'}}</button><button @click="d.pin(id)">移除</button></div>
        </section>
        <section class="panel card stack"><h2>保存的视图</h2><p class="muted">{{d.photoTools?'搜索照片后点击“保存智能相册”，每次打开按条件查找最新照片。':'搜索时点击“保存视图”或“保存智能相册”。打开后可以修改条件并另存。'}}</p>
          <div class="lib-row" v-for="v in views" :key="v.id">
            <div class="flex1"><button class="link" @click="restore(v)" :disabled="!!v.scope&&(!d.map[v.scope]||!!d.map[v.scope].trash)">{{v.title}}</button>
            <small>{{v.scope&&(!d.map[v.scope]||d.map[v.scope].trash)?'原位置不可用':v.scope?d.pathOf(v.scope):d.spaceNames[v.spaceScope||'all']}} · {{v.query||'高级筛选'}}</small></div>
            <button @click="remove(v)">移除视图</button></div>
          <div><button class="link" v-if="d.photoTools" @click="d.searchPhotos()">搜索照片</button><button v-else class="link" @click="d.startFilter()">高级搜索</button></div>
        </section>
      </div>
      <section v-if="d.photoTools!=='smart'" class="panel card stack"><div class="line-between"><h2>重复文件报告</h2><span class="badge">{{d.duplicates.length}} 组</span></div>
        <p class="muted">按当前版本的 SHA-256 比较。每组只保留一份时可减少 {{d.bytes(duplicatesTotal)}} 的当前文件配额。实际磁盘释放取决于全部引用。</p>
        <details v-for="group in d.duplicates" :key="group[0].id">
          <summary>{{group[0].name}} · {{group.length}} 份 · 每份 {{d.bytes(group[0].size)}}</summary>
          <small style="overflow-wrap:anywhere">SHA-256 · {{group[0].hash}}</small>
          <div class="lib-row" v-for="f in group" :key="f.id">
            <file-icon :file="f"></file-icon><div class="flex1">{{f.name}}<small>{{d.pathOf(f.parent)}} · {{d.stamp(f.modified)}} · 历史 {{d.bytes(f.history)}} · 链接 {{f.shares}}</small></div>
            <button @click="d.enter(f)">预览</button><button class="link" @click="d.locate(f)">打开所在位置</button>
          </div>
        </details>
        <small v-if="!d.duplicates.length">没有完全相同的当前文件。</small>
      </section>
      <section v-if="d.photoTools!=='smart'" class="panel card stack"><div class="line-between"><h2>相似图片</h2><small>{{images.length}} 张可分析图片</small></div>
        <p>在浏览器内按明暗变化和平均颜色分组，可能有误差。结果只在本页保留，不会自动删除或合并任何文件。</p>
        <div class="actions"><button v-if="!controller" :disabled="!images.length" @click="analyze">分析相似图片</button>
          <button v-if="controller||done" @click="clear">{{controller?'停止分析':'清除分组'}}</button>
          <span role="status">{{progress||(done?'找到 '+reports.length+' 组':'')}}</span></div>
        <details v-if="issues.length"><summary>跳过 {{issues.length}} 张，查看原因</summary><p v-for="err in issues">{{err}}</p></details>
        <div v-for="(group,i) in reports"><h3>第 {{i+1}} 组 · {{group.length}} 张</h3>
          <div v-for="f in group" class="lib-row"><img :src="d.url(f.current,true)" loading="lazy" alt=""><div class="flex1">{{f.name}}<small>{{d.pathOf(f.parent)}} · {{d.bytes(f.size)}}</small></div>
            <button @click="d.enter(f)">预览</button><button class="link" @click="d.locate(f)">打开所在位置</button></div>
        </div>
      </section>
    </div>`
  };

  window.SpaceAnalysis={
    props,data:()=>({index:-1}),
    computed:{
      d,
      day(){return this.d.s.trend[this.index]||this.d.s.trend.at(-1)},
      sorted(){return [...this.d.folders].sort((a,b)=>(this.d.folderBytes[b.id]||0)-(this.d.folderBytes[a.id]||0))},
      rules(){return {files:this.d.s.rule,photos:this.d.s.photoRule}}
    },
    methods:{
      date(ts){return new Date(ts*1000).toISOString().slice(0,10)},
      rulePanel(space){this.d.$refs.library.show('rule',null,space)}
    },
    template:`<section class="panel card stack lib-block">
      <div class="line-between"><h2>空间分析</h2><button class="link" @click="d.go('library')">重复文件报告 · {{d.duplicates.length}} 组</button></div>
      <div class="lib-grid">
        <div class="stack"><h3>大文件</h3>
          <div class="line-between" v-for="f in [...d.s.nodes].filter(n=>!n.trash&&!n.folder).sort((a,b)=>b.size-a.size).slice(0,5)"><button class="link" @click="d.locate(f)">{{f.name}}</button>{{d.bytes(f.size)}}</div>
        </div>
        <div class="stack"><h3>按目录分析</h3><small>含子目录和历史版本，父子目录不可相加。</small>
          <div class="lib-list"><div v-for="f in sorted" class="line-between"><button class="link" @click="d.go('files',f.id)">{{d.pathOf(f.id)}}</button>{{d.bytes(d.folderBytes[f.id])}}</div></div>
        </div>
      </div>
      <hr><div class="line-between"><h3>容量趋势</h3><label><input type="checkbox" :checked="d.prefs.trackUsage!==false" @change="d.savePrefs({trackUsage:$event.target.checked})">记录每日用量</label></div>
      <small>最近 90 天，按 UTC 日期保留每天最后一次记录。关闭后保留已有记录，超过 90 天自动移除。</small>
      <template v-if="day">
        <div class="lib-bars"><button v-for="(p,i) in d.s.trend" :aria-label="date(p.ts)" :aria-current="p===day" @click="index=i" :title="date(p.ts)+' · '+d.bytes(p.used+p.reserved)" :style="{height:Math.min(100,100*(p.used+p.reserved)/p.quota)+'%'}"></button></div>
        <div class="line-between"><span>{{date(day.ts)}} · 已用 {{d.bytes(day.used)}} · 上传空间 {{d.bytes(day.reserved)}} / {{d.bytes(day.quota)}}</span>
        <button class="danger link" @click="d.$refs.library.show('trend')">清空容量趋势</button></div>
      </template>
      <template v-for="(rule,space) in rules"><hr><div class="line-between"><h3>{{d.spaceNames[space]}}自动清理规则</h3><span>{{rule.enabled?'保留 '+rule.days+' 天 · 已纳入 '+rule.items.length+' 项':'已关闭'}}</span><button @click="rulePanel(space)">{{space==='photos'?'设置照片规则':'设置规则'}}</button></div>
      <details v-if="rule.enabled"><summary>查看清理计划</summary><p>上次检查 {{rule.last?d.stamp(rule.last):'待执行'}} · 含指定保留版本的回收项将跳过</p>
        <div v-for="id in rule.items" class="lib-row"><button class="link" @click="d.locate(d.map[id])">{{d.map[id].name}}</button>{{d.stamp(d.map[id].trashed_at+rule.days*86400)}} 到期</div></details></template>
    </section>`
  };

  window.TaskTools={props,computed:{d},
    template:`<section class="panel card stack lib-block">
      <div class="line-between"><h2>任务概览</h2><button class="link" @click="d.exportTasks()">导出任务明细</button></div>
      <div class="lib-grid">
        <div><span class="lib-number">{{d.pending.length+d.queue.length}}</span><small>上传及排队</small></div>
        <div><span class="lib-number">{{d.problems.length+d.indexFailed.length+d.s.plans.length}}</span><small>上传异常、索引失败和待处理计划</small></div>
        <div><span class="lib-number">{{d.completed.length+d.s.records.length}}</span><small>近期结果</small></div>
      </div>
      <div class="actions">
        <button class="btn" :class="{soft:d.problemsOnly}" @click="d.problemsOnly=!d.problemsOnly">{{d.problemsOnly?'查看全部上传':'只看异常上传'}} · {{d.problems.length}}</button>
        <button @click="d.go('settings')">上传限速与通知</button>
        <button v-if="d.user.admin" @click="d.openSetting({section:'维护计划'})">维护计划与报告</button>
        <button @click="d.go('space')">自动清理规则 · 文件{{d.s.rule.enabled?'开':'关'}} · 照片{{d.s.photoRule.enabled?'开':'关'}}</button>
      </div>
      <small>最近 30 天，页面最多列出 500 条操作和 60 条已完成上传。导出包含当前排队、上传、计划、索引失败和操作结果。</small>
      <details v-if="d.s.failures.length"><summary>失败历史 · {{d.s.failures.length}} 条</summary>
        <small>仅记录失败时的原因，最多保留最近 100 条。重试时重新核对文件和目标。</small>
        <div v-for="r in d.s.failures" class="lib-row"><div class="flex1">{{d.labels[r.action]||r.action}} · {{d.map[r.node]?.name||''}} {{d.stamp(r.created)}}<small>{{r.message}}</small></div>
          <button v-if="d.map[r.node]&&((['move','copy','rename'].includes(r.action)&&!d.map[r.node].trash)||(r.action==='restore'&&d.map[r.node].trash===r.node))" @click="d.retryFile(r)">重新处理</button>
          <button v-else-if="d.map[r.node]&&!d.map[r.node].trash" @click="d.locate(d.map[r.node])">打开所在位置</button>
          <button v-else-if="r.action.startsWith('ops')&&d.user.admin" @click="d.openSetting({section:'维护计划'})">维护计划</button>
        </div>
      </details>
      <template v-if="d.queue.length||d.queuePaused">
        <div class="line-between"><h3>本页队列 · {{d.queue.length}} 项</h3>
          <button @click="d.queueToggle()">{{d.queuePaused?'继续排队':'暂停排队'}}</button></div>
        <div class="lib-list"><div v-for="(job,i) in d.queue" :key="job.key" class="lib-row">
          <span>{{i+1}}</span><div class="flex1">{{job.file.name}}<small>{{d.pathOf(job.parent)}} · {{d.bytes(job.file.size)}}</small><div class="error" v-if="job.issue">{{job.issue}}</div></div>
          <button :disabled="!i" @click="d.reorder(i)">移至队首</button><button @click="d.reorder(i,true)">移出排队</button>
        </div></div>
      </template>
    </section>`
  };
  window.DriveOptions={props,computed:{d},data(){return {limit:this.drive.prefs.uploadLimit||0}},
    watch:{'drive.prefs.uploadLimit'(v){this.limit=v||0}},
    template:`<section class="panel card stack lib-block">
      <h2>上传限速与通知</h2>
      <form class="lib-setting" @submit.prevent="d.savePrefs({uploadLimit:limit})">
        <label>上传限速（KiB/s） <input type="number" min="0" max="1048576" required v-model.number="limit"></label>
        <button :disabled="limit===(d.prefs.uploadLimit||0)">保存限速</button>
      </form>
      <small>本页所有上传共享限速，从下一片开始生效。设为 0 取消限制。</small>
      <label class="line-between">上传进度提示<input type="checkbox" :checked="d.prefs.progress!==false" @change="d.savePrefs({progress:$event.target.checked})"></label>
      <label class="line-between">分享到期提醒<input type="checkbox" :checked="d.prefs.shareReminders!==false" @change="d.savePrefs({shareReminders:$event.target.checked})"></label>
      <label class="line-between">配额提醒<select :value="d.prefs.warnAt??90" @change="d.savePrefs({warnAt:+$event.target.value})">
        <option value="0">关闭</option><option v-for="n in [75,80,90,95,100]" :value="n">达到 {{n}}%</option>
      </select></label>
      <small>通知只显示在云盘内。任务结果、失败和需要确认的操作始终可见。</small>
      <hr><h2>播放</h2>
      <label class="line-between">记录播放进度<input type="checkbox" :checked="!!d.prefs.playback" @change="d.portablePlayback($event.target.checked)"></label>
      <div class="actions"><button @click="d.portableClearPlayback()">清空播放进度</button><small>关闭后保留已有进度，最多 50 个版本。</small></div>
    </section>`
  };
  window.AccessPanel={
    props:['state','run'],data(){return {origin:location.origin,ip:'',port:Number(location.port)||7878,consent:false,busy:false,message:'',error:''}},
    methods:{
      async change(enable){
        if(this.busy)return;
        this.busy=true;this.error='';this.message='';
        try{
          await this.run({action:'localAccess',address:enable?this.ip+':'+this.port:'',confirm:this.consent,
            previous:this.state.lan.replace('http://',''),revision:this.state.lanRevision});
          this.message=enable?'局域网访问已开启，分享需逐条授权。':'已关闭局域网访问，并注销远程会话、撤回所有局域网分享授权。';
          this.consent=false
        }catch(e){this.error=e.message}finally{this.busy=false}
      }
    },
    template:`<section class="panel card stack lib-block">
      <div class="line-between"><h2>访问范围</h2><span class="badge">{{state.lan?'本机和局域网':'仅本机'}}</span></div>
      <p>当前地址 {{state.remote?'局域网登录':origin}} {{state.lan}}</p>
      <p class="muted">局域网仅在本次运行期间开放。关闭或重启后，远程会话和局域网链接授权失效。本机链接继续可用。</p>
      <p class="notice" v-if="state.remote">请在本机管理访问范围。</p>
      <div v-else-if="state.lan"><button class="danger" :disabled="busy" @click="change(false)">关闭局域网访问</button></div>
      <form v-else class="stack" @submit.prevent="change(true)">
        <div class="lib-grid"><label>本机私有 IPv4 地址<input v-model.trim="ip" required placeholder="例如 192.168.1.10"></label>
        <label>端口<input type="number" min="1024" max="65535" required v-model.number="port"></label></div>
        <label><input type="checkbox" v-model="consent" required>我确认当前网络可信。HTTP 不加密，局域网内可能有人读取登录信息和文件。</label>
        <div><button :disabled="!consent||busy">开启局域网访问</button></div>
      </form>
      <p role="status" v-if="message||error" :class="{error:!!error}">{{error||message}}</p>
    </section>`
  }
})();
