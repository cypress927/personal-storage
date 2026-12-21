'use strict';
(()=>{
  const byName=new Intl.Collator('zh-Hans-CN',{numeric:true});
  const props=['drive'],d=function(){return this.drive};
  const live=f=>f&&!f.trash;
  const sum=rows=>rows.reduce((total,f)=>total+f.size,0);
  function exportJSON(name,data){
    const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    const a=document.createElement('a');a.href=url;a.download=name;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  window.LibraryMixin={
    data:()=>({scopeId:0,ascending:false}),
    computed:{
      usagePercent(){return Math.floor(100*(this.user.used+this.user.reserved)/this.user.quota)},
      quotaWarning(){return this.usagePercent>=(this.prefs.warnAt??90)&&(this.prefs.warnAt??90)>0},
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
        const cmp=this.sortBy==='relevance'?this.visualScores[a.id]-this.visualScores[b.id]:
          this.sortBy==='name'?byName.compare(a.name,b.name):this.sortBy==='kind'?byName.compare(type(a),type(b)):
          this.sortBy==='size'?size(a)-size(b):(a.trashed_at||a.modified)-(b.trashed_at||b.modified);
        return (cmp||a.id-b.id)*(this.ascending?1:-1)
      },
      isPinned(id){return !!this.prefs.places?.includes(id)},
      async pin(id){
        const remove=this.isPinned(id);
        if(await this.savePrefs({places:(items=[])=>remove?items.filter(i=>i!==id):[...new Set([...items,id])]}))
          this.feedback(remove?'已移出常用位置':'已添加常用位置',this.map[id]?.name||'')
      },
      retryFile(record){
        const f=this.map[record.node];
        if(!f||record.action==='restore'&&f.trash!==f.id||record.action!=='restore'&&f.trash)return;
        this.open(record.action,f)
      },
      exportTasks(){
        exportJSON('云盘任务明细.json',{time:new Date().toISOString(),uploads:this.s.uploads.map(t=>({...t,issue:this.uploadIssue(t)})),
          failures:this.s.failures,queued:this.queue.map(j=>({name:j.file.name,size:j.file.size,issue:j.issue||'',parent:j.parent})),
          pending:this.s.plans,records:this.s.records.map(({action,created,name,count,node,success,message})=>({action,created,name,count,node,success,message,title:labels[action]})),
          failedIndexes:this.indexFailed.map(f=>({name:f.name,error:f.indexError})),recycle:this.s.rule,photoRecycle:this.s.photoRule,
          maintenance:this.s.admin?.ops?.reports});
        this.feedback('已请求下载任务明细')
      }
    }
  };

  window.LibraryPanel={
    props,
    data:()=>({mode:'',items:[],rev:0,prefix:'',suffix:'',find:'',replace:'',number:false,start:1,overrides:{},
      title:'',ruleSpace:'files',enabled:false,days:30,include:false,confirm:false,problem:'',busy:false,viewId:''}),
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
        }else if(mode==='rename')this.items=this.d.pickedRows;
        else if(mode==='view')this.viewId=uid();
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
            if(this.d.visualQuery)throw Error('以图搜图仅本次有效，请移除图片后再保存。');
            const title=this.title.trim();
            if(!title)throw Error('请填写视图名称');
            const views=this.d.prefs.views||[];
            if(views.some(v=>v.title===title))throw Error('视图名称已存在，请换一个名称');
            const view={id:this.viewId,...this.d.searchRange,title,query:this.d.query,filter:this.d.filter,scope:this.d.scopeId,sort:this.d.sortBy,ascending:this.d.ascending};
            payload=this.d.preferencePayload('views',[...views,view])
          }else if(this.mode==='rule'){
            payload={action:'recycleRule',space:this.ruleSpace,enabled:this.enabled,days:this.days,include:this.include,rev:this.rev,confirm:this.confirm,items:this.items.map(n=>[n.id,n.rev])}
          }else if(this.mode==='trend')payload={action:'clearTrend'};
          else{
            if(this.changes.some(x=>x.error)||!this.count)throw Error('请先核对名称');
            payload={action:'batchRename',items:this.changes.map(({f,name})=>({id:f.id,rev:f.rev,name}))}
          }
          await this.d.run(payload,this.items);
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

  window.LibraryPage={
    props,
    computed:{
      d,
      views(){return (this.d.prefs.views||[]).filter(v=>!this.d.photoTools||v.spaceScope==='photos')},
      duplicatesTotal(){return this.d.duplicates.reduce((s,g)=>s+sum(g)-g[0].size,0)},
    },
    methods:{
      restore(v){
        if(v.scope&&!live(this.d.map[v.scope]))return;
        this.d.go('files',v.scope||0);this.d.scopeId=v.scope||0;this.d.restoreRange(v);
        this.d.query=v.query;this.d.filter=v.filter;this.d.sortBy=v.sort;this.d.ascending=v.ascending
      },
      remove(v){this.d.open('removeView',v)}
    },
    template:`<div class="lib-block stack">
      <div v-if="d.photoTools" class="line-between"><h2>媒体空间 · {{d.photoTools==='smart'?'智能相册':'重复与相似'}}</h2><button @click="d.go('photos')">返回媒体空间</button></div>
      <div class="lib-grid" v-if="d.photoTools==='smart'||(!d.photoTools&&d.section==='places')">
        <section v-if="!d.photoTools" class="panel card stack"><h2>常用位置</h2><p class="muted">打开文件夹，点击“添加常用位置”即可固定到这里。</p>
          <div class="lib-row" v-for="id in d.prefs.places" :key="id"><button class="link flex1" :disabled="!d.map[id]||!!d.map[id].trash" @click="d.go('files',id)">{{d.map[id]&&!d.map[id].trash?d.pathOf(id):'原位置不可用'}}</button><button @click="d.pin(id)">移除</button></div>
        </section>
        <section class="panel card stack"><h2>保存的视图</h2><p class="muted">{{d.photoTools?'搜索媒体后点击“保存智能相册”，每次打开按条件查找最新媒体。':'搜索时点击“保存视图”或“保存智能相册”。打开后可以修改条件并另存。'}}</p>
          <div class="lib-row" v-for="v in views" :key="v.id">
            <div class="flex1"><button class="link" @click="restore(v)" :disabled="!!v.scope&&(!d.map[v.scope]||!!d.map[v.scope].trash)">{{v.title}}</button>
            <small>{{v.scope&&(!d.map[v.scope]||d.map[v.scope].trash)?'原位置不可用':v.scope?d.pathOf(v.scope):d.spaceNames[v.spaceScope||'all']}} · {{v.query||'高级筛选'}}</small></div>
            <button @click="remove(v)">移除视图</button></div>
          <div><button class="link" v-if="d.photoTools" @click="d.searchPhotos()">搜索媒体</button><button v-else class="link" @click="d.startFilter()">高级搜索</button></div>
        </section>
      </div>
      <section v-if="d.photoTools==='reports'||d.section==='duplicates'" class="panel card stack"><div class="line-between"><h2>重复文件报告</h2><span class="badge">{{d.duplicates.length}} 组</span></div>
        <p class="muted">这些原件的内容完全相同。每组保留一份并彻底删除其他副本，可减少 {{d.bytes(duplicatesTotal)}} 的当前文件配额。已去重的副本可能不释放磁盘空间。</p>
        <details v-for="group in d.duplicates" :key="group[0].id">
          <summary>{{group[0].name}} · {{group.length}} 份 · 每份 {{d.bytes(group[0].size)}}</summary>
          <small style="overflow-wrap:anywhere">原件 SHA-256 · {{group[0].hash}}<template v-if="group[0].live"> · 实况视频 SHA-256 · {{group[0].live.hash}}</template></small>
          <div class="lib-row" v-for="f in group" :key="f.id">
            <file-icon :file="f"></file-icon><div class="flex1">{{f.name}}<small>{{d.pathOf(f.parent)}} · {{d.stamp(f.modified)}} · 历史 {{d.bytes(f.history)}} · 链接 {{f.shares}}</small></div>
            <button @click="d.enter(f)">预览</button><button class="link" @click="d.locate(f)">打开所在位置</button>
          </div>
        </details>
        <small v-if="!d.duplicates.length">没有完全相同的当前文件。</small>
      </section>
      <file-tasks v-if="d.photoTools==='reports'||d.section==='similar'" :drive="d" :scope="d.photoTools?'photos':'all'"></file-tasks>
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
      <template v-if="d.section==='analysis'">
      <div class="line-between"><h2>占用分析</h2><button class="link" @click="d.goSection('library','duplicates')">重复文件报告 · {{d.duplicates.length}} 组</button></div>
      <div class="lib-grid">
        <div class="stack"><h3>大文件</h3><small>两个空间中最大的 5 份当前原件</small>
          <div class="line-between" v-for="f in [...d.s.nodes].filter(n=>!n.trash&&!n.folder).sort((a,b)=>b.size-a.size).slice(0,5)"><button class="link" @click="d.locate(f)">{{f.name}}</button>{{d.bytes(f.size)}}</div>
        </div>
        <div class="stack"><h3>按目录分析</h3><small>含子目录和历史版本，父子目录不可相加。</small>
          <p v-if="!sorted.length">暂无文件夹</p><div class="lib-list"><div v-for="f in sorted" class="line-between"><button class="link" @click="d.go('files',f.id)">{{d.pathOf(f.id)}}</button>{{d.bytes(d.folderBytes[f.id])}}</div></div>
        </div>
      </div>
      </template>
      <template v-else-if="d.section==='trend'">
      <div class="line-between"><h2>容量趋势</h2><label data-setting="记录每日用量"><input type="checkbox" :disabled="d.pendingAction('prefs')" :checked="d.prefs.trackUsage!==false" @change="d.savePrefs({trackUsage:$event.target.checked})">记录每日用量</label></div>
      <small>最近 90 天，按 UTC 日期保留每天最后一次记录。关闭后保留已有记录，超过 90 天自动移除。</small>
      <template v-if="day">
        <div class="lib-bars"><button v-for="(p,i) in d.s.trend" :aria-label="date(p.ts)" :aria-current="p===day" @click="index=i" :title="date(p.ts)+' · '+d.bytes(p.used+p.reserved)" :style="{height:Math.min(100,100*(p.used+p.reserved)/p.quota)+'%'}"></button></div>
        <div class="line-between"><span>{{date(day.ts)}} · 已用 {{d.bytes(day.used)}} · 上传空间 {{d.bytes(day.reserved)}} / {{d.bytes(day.quota)}}</span>
        <button class="danger link" @click="d.$refs.library.show('trend')">清空容量趋势</button></div>
      </template>
      <p v-else class="muted">暂无每日记录。</p>
      </template>
      <template v-else>
      <h2>自动清理规则</h2><p class="muted">两个空间分别设置。关闭规则会停止后续清理，已经彻底删除的项目无法恢复。</p>
      <template v-for="(rule,space) in rules"><hr><div class="line-between"><h3>{{d.spaceNames[space]}}自动清理规则</h3><span>{{rule.enabled?'保留 '+rule.days+' 天 · 已纳入 '+rule.items.length+' 项':'已关闭'}}</span><button @click="rulePanel(space)">{{space==='photos'?'设置照片规则':'设置规则'}}</button></div>
      <details v-if="rule.enabled"><summary>查看清理计划</summary><p>上次检查 {{rule.last?d.stamp(rule.last):'待执行'}} · 含指定保留版本的回收项将跳过</p>
        <div v-for="id in rule.items" class="lib-row"><button class="link" @click="d.locate(d.map[id])">{{d.map[id].name}}</button>{{d.stamp(d.map[id].trashed_at+rule.days*86400)}} 到期</div></details></template>
      </template>
    </section>`
  };

  window.AccessPanel={
    props:['state','run','refresh'],
    data(){
      // The suggestion seeds a new draft. Polling may change the recommendation,
      // never the address or port the administrator is editing.
      return {origin:location.origin,ip:this.state.lanIp||'',port:Number(location.port)||7878,
        consent:false,busy:'',message:'',error:'',intent:{}}
    },
    watch:{
      'state.lanRevision'(){
        this.intent={};this.consent=false;this.message=this.error=''
      }
    },
    methods:{
      edit(){
        this.consent=false;this.message=this.error=''
      },
      async reload(){
        if(this.busy)return;
        this.busy='刷新';this.message=this.error='';
        try{
          if(await this.refresh())this.message='已刷新访问范围。';
          else this.error='刷新失败，请检查网盘主机和网络连接后重试。'
        }finally{this.busy=''}
      },
      async copy(){
        if(this.busy)return;
        const address=this.state.lan;
        this.busy='复制';this.message=this.error='';
        try{
          await navigator.clipboard.writeText(address);
          if(address===this.state.lan)this.message='已复制局域网地址。'
        }catch{
          if(address!==this.state.lan)return;
          this.message='请手动复制上方的局域网地址。';
          this.$refs.address?.focus();
          if(this.$refs.address)window.getSelection()?.selectAllChildren(this.$refs.address)
        }finally{this.busy=''}
      },
      async change(enable){
        if(this.busy||this.state.remote||(enable&&!this.consent))return;
        const address=enable?this.ip+':'+this.port:'';
        this.busy=enable?'开启':'关闭';this.error=this.message='';
        try{
          await this.run({action:'localAccess',address,confirm:this.consent,
            previous:this.state.lan.replace('http://',''),revision:this.state.lanRevision},this.intent,{quiet:true});
          if(this.state.lan!==(enable?'http://'+address:'')){
            this.error='访问范围已再次变化，请核对当前状态。';
            return
          }
          this.message=enable?'已开启局域网访问。':'已关闭局域网访问，远程会话和局域网分享授权已失效。'
        }catch(e){this.error=e.message}finally{this.busy=''}
      }
    },
    template:`<section class="panel card stack lib-block" :aria-busy="!!busy">
      <div class="line-between">
        <h2>访问范围</h2>
        <span class="badge">{{state.lan?'本机和局域网':'仅本机'}}</span>
        <button class="link" :disabled="!!busy" @click="reload">{{busy==='刷新'?'正在刷新…':'刷新状态'}}</button>
      </div>
      <p v-if="!state.remote">本机地址 <code>{{origin}}</code></p>
      <p class="muted">仅本次运行有效。关闭局域网访问或重启服务后，远程会话和局域网分享授权失效，本机链接仍可用。</p>
      <template v-if="state.lan">
        <p>在同一局域网的其他设备上打开下方地址，用网盘账号登录。分享链接需逐条允许局域网访问。</p>
        <div class="line-between lan-address">
          <code tabindex="0" ref="address">{{state.lan}}</code>
          <button :disabled="!!busy" @click="copy">{{busy==='复制'?'正在复制…':'复制局域网地址'}}</button>
        </div>
        <small>HTTP 不加密，请仅在可信网络中使用。</small>
      </template>
      <p class="notice" v-if="state.remote">请在网盘主机上打开本机地址管理访问范围。</p>
      <div v-else-if="state.lan">
        <button class="danger" :disabled="!!busy" @click="change(false)">{{busy==='关闭'?'正在关闭…':'关闭局域网访问'}}</button>
      </div>
      <form v-else class="stack" @submit.prevent="change(true)">
        <p>开启后，同一局域网的其他设备可用网盘账号登录。分享链接仍需逐条授权。</p>
        <div class="lib-grid" @input="edit">
          <label>本机私有 IPv4 地址<input v-model.trim="ip" :disabled="!!busy" required placeholder="例如 192.168.1.10" autocomplete="off" spellcheck="false"></label>
          <label>端口<input type="number" min="1024" max="65535" required v-model.number="port" :disabled="!!busy"></label>
        </div>
        <small v-if="state.lanIp">推荐地址 {{state.lanIp}}。请核对是否为这台主机在目标局域网中的地址，可手动修改。</small>
        <small v-else>未检测到推荐地址。请在网盘主机的网络设置中查看 IPv4 地址并手动填写。</small>
        <label><input type="checkbox" v-model="consent" required :disabled="!!busy">我确认当前网络可信。HTTP 不加密，登录信息和文件可能被他人读取。</label>
        <div><button class="btn primary" :disabled="!consent||!!busy">{{busy==='开启'?'正在开启…':'开启局域网访问'}}</button></div>
      </form>
      <p role="status" v-if="message||error" :class="{error:!!error}">{{error||message}}</p>
    </section>`
  }
})();
