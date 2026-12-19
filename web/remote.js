'use strict';

// The browser manages definitions and reads progress. It never owns a run.
(() => {
  const tabs={tasks:'备份任务',stores:'管理存储',recover:'取回整站备份',history:'运行记录'};
  window.adminDestinations['外部备份']=[...Object.values(tabs),'新建任务'];
  Object.assign(window.jobLabels,{
    remoteStore:'保存存储',remotePlan:'保存备份任务',remoteControl:'管理备份任务',
    remoteForget:'移除存储',remoteFetch:'取回整站备份',remoteClear:'清空运行记录'
  });
  const kinds={site:'整站备份到外部',push:'网盘文件到外部',pull:'外部文件到网盘'};
  const storage={local:'本地或已挂载目录',webdav:'WebDAV',sftp:'SFTP',smb:'Samba / SMB'};
  const modes={on:'已启用',paused:'已暂停',off:'已关闭'};
  const statuses={
    idle:'尚未运行',queued:'排队中',running:'执行中',stopping:'正在停止',
    done:'已完成',failed:'失败',blocked:'等待处理',retry:'等待重试',paused:'已暂停',stopped:'已停止'
  };
  const commands={run:'立即运行',stop:'停止本次',pause:'暂停任务',resume:'继续任务',off:'关闭任务',delete:'删除任务'};
  const effects={
    stop:'结束本次执行并清理临时内容。已写入的内容保留，后续计划仍会执行。',
    pause:'暂停当前执行和后续计划。继续时可接着处理。',
    resume:'重新启用任务，按原设置执行。暂停的操作可能立即继续。',
    off:'停止本次执行和后续计划，保留设置和已写入的内容。之后可以重新启用。',
    delete:'永久删除任务及其设置。原件和已写入的内容全部保留，旧副本不再由本任务清理。'
  };
  const active=status=>['queued','running','stopping','retry'].includes(status);
  const issue=status=>['failed','blocked'].includes(status);
  function actionTitle(p,op){
    if(op==='run'&&issue(p.status))return p.kind==='fetch'?'重试取回':'重试任务';
    if(op==='resume'&&p.mode==='off')return '重新启用';
    return commands[op]
  }
  const join=(dir,name)=>dir?dir+'/'+name:name;
  const parent=path=>path.split('/').slice(0,-1).join('/');
  const basename=path=>path.split('/').at(-1);
  const trigger=p=>p.trigger==='manual'?'手动运行':p.trigger==='change'
    ?'变更稳定 '+p.minutes+' 秒后运行':'每 '+p.minutes+' 分钟';
  const retention=p=>p.keep?'保留最近 '+p.keep+' 份':'全部保留';
  const address=s=>s.kind==='local'?s.root:
    [s.host+(s.port?':'+s.port:''),s.share,s.root].filter(Boolean).join('/');
  const planFields=['id','rev','name','kind','store','node','path','folder','policy','keep','conflict','trigger','minutes','retries','mode'];
  const storeFields=['id','rev','name','kind','root','host','port','user','share','domain','hostKey','readOnly'];
  const sameEndpoint=(old,draft)=>old&&['kind','root','host','port','user','share','domain','hostKey']
    .every(k=>(old[k]||'')===(draft[k]||''));
  const copy=(fields,value)=>Object.fromEntries(fields.map(k=>[k,value[k]]));
  function blankStore(kind){
    return {kind,name:'',root:'',host:'',user:'',share:'',domain:'',hostKey:'',readOnly:false,
      port:kind==='sftp'?22:kind==='smb'?445:0,password:''};
  }
  function blankPlan(){
    return {kind:'site',name:'',store:0,node:0,path:'',folder:true,policy:'copies',keep:7,
      trigger:'manual',minutes:60,retries:0,mode:'on',conflict:'stop'};
  }

  // Browsing is explicit. Opening a folder never commits a choice.
  const ExternalBrowser={
    props:{store:Object,purpose:String,bytes:Function},
    emits:['choose'],
    data:()=>({directory:'',entries:null,loading:false,error:''}),
    mounted(){if(this.purpose==='test')this.read('')},
    methods:{
      async read(path){
        if(this.loading)return;
        this.loading=true;this.error='';
        const {id,rev}=this.store;
        try{
          const data=await request('/api/remote',{store:id,rev,path});
          this.entries=data.entries;this.directory=path;
        }catch(error){this.error=error.message}
        finally{this.loading=false}
      },
      parent,join,
      pick(path,folder){
        this.$emit('choose',{path,folder});
        this.entries=null
      }
    },
    template:`
      <div class="remote-browser stack" :aria-busy="loading">
        <div class="actions">
          <button type="button" v-if="!entries" :disabled="loading" @click="read('')">{{purpose==='test'?'重新测试':'浏览存储'}}</button>
          <template v-else>
            <button type="button" :disabled="loading||!directory" @click="read(parent(directory))">上一级</button>
            <button type="button" :disabled="loading" @click="read(directory)">刷新目录</button>
            <button type="button" v-if="purpose!=='test'" :disabled="loading" @click="entries=null;error=''">收起目录</button>
          </template>
          <span v-if="loading" role="status"><span class="wait-icon"></span> 正在读取目录…</span>
        </div>
        <p v-if="error" role="alert" class="error">{{error}}</p>
        <template v-if="entries">
          <p v-if="purpose==='test'" class="admin-tip" role="status">连接成功，已读取目录。未测试写入。</p>
          <strong>{{store.name}} / {{directory||'根目录'}}</strong>
          <div v-if="purpose!=='test'" class="actions">
            <button type="button" v-if="directory" :disabled="loading" @click="pick(directory,true)">选择当前目录</button>
            <small v-else>请选择子目录，或直接填写相对路径。</small>
          </div>
          <div class="remote-entries" tabindex="0" :key="directory">
            <p class="muted" v-if="!entries.length">目录为空</p>
            <div class="line-between" v-for="item in entries" :key="item.name">
              <button type="button" v-if="item.dir" class="link" :disabled="loading" @click="read(join(directory,item.name))"><ic n="Folder"></ic>{{item.name}}</button>
              <span v-else>{{item.name}} · {{bytes(item.size)}}</span>
              <button type="button" v-if="purpose!=='test'&&(item.dir||purpose==='pull')" :disabled="loading"
                :aria-label="'选择 '+item.name" @click="pick(join(directory,item.name),item.dir)">选择</button>
            </div>
          </div>
        </template>
      </div>`
  };

  const StoreEditor={
    props:{draft:Object,store:Object,locked:Boolean,helper:Boolean},
    data:()=>({storage}),
    computed:{
      reuse(){return this.store?.hasPassword&&sameEndpoint(this.store,this.draft)},
      anonymous(){return this.draft.kind==='webdav'&&this.draft.readOnly},
      needsPassword(){return !this.reuse&&this.draft.kind!=='smb'&&(!this.anonymous||!!this.draft.user)}
    },
    methods:{
      change(kind){Object.assign(this.draft,blankStore(kind),{name:this.draft.name,readOnly:this.draft.readOnly,forgetPassword:false})}
    },
    template:`
      <div class="stack">
        <label>存储名称<input required autofocus maxlength="80" v-model.trim="draft.name" placeholder="例如 家庭 NAS"></label>
        <p v-if="locked" class="muted">这个位置已绑定任务或需要重新授权。要更改地址、账号或权限，请添加新存储。</p>
        <fieldset class="remote-fields stack" :disabled="locked">
          <label>连接方式<select :value="draft.kind" @change="change($event.target.value)">
            <option v-for="(title,key) in storage" :value="key">{{title}}</option>
          </select></label>
          <template v-if="draft.kind==='local'">
            <label>主机上的绝对路径<input required v-model="draft.root" placeholder="例如 /Volumes/Backup/Drive"></label>
            <small>选择网盘主机上已存在的独立目录。网络共享需先挂载，不能使用网盘程序、数据、模型或助手所在目录。</small>
            <small>首次连接会记住磁盘和目录。若磁盘脱机，请重新挂载原盘。更换磁盘或目录需另建存储。</small>
          </template>
          <template v-else>
            <p v-if="!helper" class="notice">请先在网盘主机的仓库运行 <code>python3 repo.py helper --install</code>，确认程序旁的 helpers 目录已安装网络助手。</p>
            <label v-if="draft.kind==='webdav'">WebDAV 地址<input required type="url" v-model.trim="draft.host" placeholder="https://nas.example.com/dav/"></label>
            <div v-else class="remote-pair">
              <label>主机名或 IP<input required v-model.trim="draft.host" placeholder="nas.example.com"></label>
              <label>端口<input required type="number" min="1" max="65535" v-model.number="draft.port"></label>
            </div>
            <template v-if="draft.kind==='smb'">
              <label>SMB 共享名<input required v-model="draft.share"></label>
              <label>域（可选）<input v-model="draft.domain"></label>
            </template>
            <label v-if="draft.kind==='sftp'">可信主机密钥<textarea required rows="3" spellcheck="false"
              placeholder="粘贴已核对的 known_hosts 主机行" v-model.trim="draft.hostKey"></textarea></label>
            <label>远端子目录（可选）<input v-model="draft.root" placeholder="例如 Backup/Drive"></label>
            <label>用户名<input v-model="draft.user" :required="!anonymous" autocomplete="off"></label>
          </template>
          <label><input type="checkbox" v-model="draft.readOnly">只读，只允许导入和取回备份</label>
        </fieldset>
        <template v-if="draft.kind!=='local'">
          <small v-if="draft.kind==='webdav'">WebDAV 使用 HTTPS。匿名读取请勾选只读，并同时留空用户名和密码。</small>
          <label>密码<input type="password" autocomplete="new-password" :required="needsPassword" v-model="draft.password"
            :disabled="reuse&&draft.forgetPassword" :placeholder="reuse?'留空保留原密码':'填写连接密码'"></label>
          <label v-if="reuse&&draft.kind==='smb'"><input type="checkbox" v-model="draft.forgetPassword">清除已保存的密码</label>
          <p v-if="!reuse&&store?.hasPassword" class="notice">连接信息已变化。保存后将清除原密码，如需登录请重新填写。</p>
          <small>请使用专用低权限账号。密码未加密，保存在本机数据库。整站备份不含密码。</small>
        </template>
        <p class="notice" v-if="store?.authorized===false">恢复后请核对实际位置，保存即重新授权。原任务仍需手动启用。</p>
      </div>`
  };

  const PlanSummary={
    props:{p:Object,store:Object,localPath:String},
    computed:{
      external(){return this.store?this.store.name+' / '+this.p.path:'存储不可用'},
      source(){return this.p.kind==='site'?'所有账号的文件和媒体':this.p.kind==='push'?this.localPath:this.external},
      target(){return this.p.kind==='pull'?join(this.localPath,basename(this.p.path)):this.external},
      policy(){
        if(this.p.kind==='site')return '整站恢复点 · '+retention(this.p);
        if(this.p.policy==='copies')return '独立副本 · '+retention(this.p);
        return (this.p.kind==='pull'?'保存新版本':'更新已备份文件')+' · '+
          ({stop:'冲突时等待处理',rename:'冲突时另存',overwrite:this.p.folder?'允许合并目录并覆盖文件':'允许接管并覆盖'})[this.p.conflict]
      }
    },
    methods:{trigger,address},
    template:`
      <dl class="remote-flow">
        <dt>来源</dt><dd>{{source}}</dd>
        <dt>目标</dt><dd>{{target}}</dd>
        <dt v-if="store">外部位置</dt><dd v-if="store">{{address(store)}}</dd>
        <dt>保存方式</dt><dd>{{policy}}</dd>
        <dt>触发方式</dt><dd>{{trigger(p)}} · {{p.retries?'失败后最多重试 '+p.retries+' 次':'仅手动重试'}}</dd>
      </dl>`
  };

  const PlanEditor={
    components:{ExternalBrowser},
    props:{draft:Object,stores:Array,nodes:Object,bytes:Function,pathOf:Function},
    data:()=>({kinds,query:''}),
    computed:{
      p(){return this.draft},
      eligible(){return this.stores.filter(s=>s.authorized&&(this.p.kind==='pull'||!s.readOnly))},
      store(){return this.eligible.find(s=>s.id===this.p.store)},
      source(){return this.p.node?this.nodes[this.p.node]?.name:'个人文件'},
      // Render a bounded number of options, keeping the selection intact.
      choices(){
        const query=this.query.trim().toLowerCase();
        const current=this.nodes[this.p.node];
        const files=current?[current]:[];
        for(const n of Object.values(this.nodes)){
          if(files.length>=101)break;
          if(n===current||(!n.folder&&this.p.kind==='pull'))continue;
          if(!query||n.name.toLowerCase().includes(query))files.push(n)
        }
        return files
      }
    },
    methods:{
      address,
      direction(kind){
        Object.assign(this.p,blankPlan(),{kind,name:this.p.name,policy:kind==='site'?'copies':'replace',keep:kind==='site'?7:0});
        if(kind==='push')this.p.path=this.source;
        this.query=''
      },
      selectNode(id){
        const old=this.source;
        this.p.node=id;
        if(this.p.kind==='push'){
          this.p.folder=!id||!!this.nodes[id]?.folder;
          if(!this.p.path||basename(this.p.path)===old)this.p.path=join(parent(this.p.path),this.source)
        }
      },
      choose({path,folder}){
        this.p.path=this.p.kind==='push'?join(path,this.source):path;
        if(this.p.kind==='pull')this.p.folder=folder
      },
      chooseTrigger(trigger){
        if(trigger!==this.p.trigger){this.p.trigger=trigger;this.p.minutes=trigger==='change'?10:60}
      }
    },
    template:`
      <div class="stack">
        <label v-if="!p.id">备份方向<select :value="p.kind" @change="direction($event.target.value)">
          <option v-for="(label,key) in kinds" :value="key">{{label}}</option>
        </select></label>
        <label>任务名称<input required autofocus maxlength="80" v-model.trim="p.name" placeholder="例如 每日归档"></label>
        <p class="muted" v-if="p.id">来源、目标和保存方式已固定。要更换位置或改变方向，请新建任务。</p>
        <template v-else>
          <template v-if="p.kind!=='site'">
            <h3>{{p.kind==='push'?'从我的文件中选择':'保存到我的文件'}}</h3>
            <input type="search" v-model="query" aria-label="筛选网盘项目" placeholder="按名称查找">
            <label>{{p.kind==='push'?'网盘来源':'网盘目标文件夹'}}
              <select :value="p.node" @change="selectNode(+$event.target.value)">
                <option :value="0">我的文件</option>
                <option v-for="n in choices" :value="n.id" :key="n.id">{{pathOf(n.id)}}</option>
              </select>
            </label>
            <small v-if="choices.length>=101">当前只列出部分结果，可输入更完整的名称。</small>
            <small>{{pathOf(p.node)}} · 仅限当前账号的文件空间</small>
          </template>
          <p v-else>包含所有账号、文件、媒体、历史版本、回收站和已有索引。恢复点可独立取回。</p>
          <label>外部存储<select required :value="p.store||''" @change="p.store=+$event.target.value">
            <option value="" disabled>选择存储位置</option>
            <option v-for="s in eligible" :key="s.id" :value="s.id">{{s.name}} · {{s.readOnly?'只读':'读写'}}</option>
          </select></label>
          <p v-if="!eligible.length" class="notice">当前没有可用的{{p.kind==='pull'?'':'可写'}}存储。请先在“管理存储”添加或重新授权，只有导入支持只读位置。</p>
          <template v-if="store">
            <small>{{address(store)}}</small>
            <external-browser :key="store.id+'-'+p.kind" :store="store" :purpose="p.kind" :bytes="bytes" @choose="choose"></external-browser>
            <label v-if="p.kind==='pull'">外部来源类型<select v-model="p.folder">
              <option :value="false">文件</option><option :value="true">文件夹</option>
            </select></label>
            <label>{{p.kind==='site'?'恢复点专用目录':p.kind==='push'?'外部目标路径':'外部来源路径'}}
              <input required v-model="p.path" :placeholder="p.kind==='site'?'例如 Drive/site':'例如 Documents/账本.xlsx'">
            </label>
            <small>填写存储内的相对路径。{{p.kind==='site'?'请使用独立的子目录。':p.kind==='push'?'选择目录后自动附加来源名称，可直接修改末段。':'包含文件或目录名，末段名称用于保存。'}}</small>
          </template>
          <label v-if="p.kind!=='site'">保存方式<select v-model="p.policy" @change="p.conflict='stop';p.keep=0">
            <option value="replace">{{p.kind==='pull'?'保存为新版本':'更新已备份文件'}}</option>
            <option value="copies">独立副本</option>
          </select></label>
        </template>
        <template v-if="p.kind==='site'||p.policy==='copies'">
          <label>保留份数<input type="number" min="0" max="1000" required v-model.number="p.keep"></label>
          <small>0 表示全部保留。新副本成功后才轮换本任务的旧副本，跳过已修改的内容。</small>
        </template>
        <template v-else>
          <label>目标冲突时<select v-model="p.conflict">
            <option value="stop">停止并等待处理</option>
            <option value="rename">改名另存</option>
            <option value="overwrite">{{p.folder?'允许合并目录并覆盖文件':'允许接管并覆盖'}}</option>
          </select></label>
          <small>目标已有同名{{p.folder?'文件或文件夹':'文件'}}，或上次备份后被其他人修改时，按此选择处理。</small>
        </template>
        <hr>
        <label>触发方式<select :value="p.trigger" @change="chooseTrigger($event.target.value)">
          <option value="manual">手动运行</option><option value="interval">按间隔运行</option>
          <option v-if="p.kind==='push'" value="change">网盘变更后运行</option>
        </select></label>
        <label v-if="p.trigger==='interval'">间隔分钟数<input type="number" min="1" max="525600" required v-model.number="p.minutes"></label>
        <label v-if="p.trigger==='change'">变更后等待秒数<input type="number" min="1" max="3600" required v-model.number="p.minutes"></label>
        <small v-if="p.trigger==='change'">启用后先备份一次，之后短时间的多次变更合并为一次。</small>
        <label>失败后自动重试<select v-model.number="p.retries"><option :value="0">不自动重试</option>
          <option v-for="n in 5" :key="n" :value="n">{{n}} 次</option>
        </select></label>
        <small>自动重试会逐次延长等待。{{p.trigger!=='manual'?'用完次数后仍按计划触发。':''}}冲突始终等你处理。</small>
      </div>`
  };

  window.RemotePanel={
    components:{PlanEditor,StoreEditor,PlanSummary,ExternalBrowser},
    props:{state:Object,run:Function,refresh:Function,bytes:Function,stamp:Function},
    emits:['verify'],
    data:()=>({
      tabs,kinds,storage,modes,statuses,effects,tab:'tasks',
      info:null,reading:false,stale:'',notice:'',busy:false,
      dialog:'',draft:{},origin:null,review:false,consent:false,problem:'',
      storeId:0,path:'',points:null,checking:false,lookupError:'',
      timer:null,sequence:0,listing:0
    }),
    computed:{
      stores(){return this.info?.stores||[]},
      plans(){return this.info?.plans||[]},
      history(){return this.info?.history||[]},
      fetching(){return this.info?.fetch},
      available(){return this.stores.filter(s=>s.authorized)},
      recoveryStore(){return this.available.find(s=>s.id===this.storeId)},
      nodes(){return Object.fromEntries(this.state.nodes.filter(n=>!n.trash&&n.space==='files').map(n=>[n.id,n]))},
      locked(){return this.origin&&(!this.origin.authorized||this.used(this.origin))},
      currentStore(){return this.store(this.draft.store)},
      command(){
        switch(this.dialog){
          case 'plan':return this.review?'保存任务':'核对任务';
          case 'store':return this.origin?.authorized===false?'重新授权':'保存存储';
          case 'control':return actionTitle(this.origin,this.draft.op);
          case 'forget':return '移除存储';
          case 'fetch':return '确认取回';
          case 'clear':return '清空运行记录';
          default:return ''
        }
      },
      heading(){
        if(this.dialog==='store')return this.origin?'编辑存储':'添加存储';
        if(this.dialog==='plan')return this.review?'核对任务':this.origin?'编辑任务':'新建任务';
        if(this.dialog==='test')return '测试连接';
        if(this.dialog==='fetch')return '取回整站备份';
        return this.command
      },
      destructive(){return ['clear','forget'].includes(this.dialog)||this.draft.op==='delete'},
      showPlan(){return this.dialog==='plan'&&this.draft.id&&!this.review},
      takeover(){
        const p=this.dialog==='control'?this.origin:this.draft;
        return p?.kind!=='site'&&p?.policy==='replace'&&p?.conflict==='overwrite'
      }
    },
    watch:{
      problem(message){if(message)this.$nextTick(()=>this.$refs.problem?.focus())},
      'recoveryStore.rev'(){this.resetPoints()}
    },
    mounted(){
      document.addEventListener('visibilitychange',this.visible);
      this.read()
    },
    beforeUnmount(){
      clearTimeout(this.timer);this.sequence++;this.listing++;
      document.removeEventListener('visibilitychange',this.visible)
    },
    methods:{
      active,issue,address,actionTitle,
      used(store){return this.plans.some(p=>p.store===store.id)||this.takingFrom(store)},
      takingFrom(store){return this.fetching?.store===store.id&&active(this.fetching.status)},
      store(id){return this.stores.find(s=>s.id===id)},
      pathOf(id){
        const path=[],seen=new Set();
        while(id){
          if(!this.nodes[id]||seen.has(id))return '原网盘位置不可用';
          seen.add(id);
          path.unshift(this.nodes[id].name);id=this.nodes[id].parent
        }
        return ['我的文件',...path].join(' / ')
      },
      visible(){
        if(document.hidden)clearTimeout(this.timer);
        else if(!this.dialog)this.read()
      },
      schedule(){
        clearTimeout(this.timer);
        if(!this.$el.isConnected||document.hidden||this.dialog)return;
        const running=this.plans.some(p=>active(p.status))||active(this.fetching?.status);
        this.timer=setTimeout(()=>this.read(),running?1300:4500)
      },
      async read(manual=false,committed=false){
        if(this.dialog&&!committed)return;
        clearTimeout(this.timer);
        const seq=++this.sequence;
        if(manual){this.reading=true;this.notice=''}
        try{
          if(manual&&!await this.refresh())throw Error('读取网盘状态失败，请重试。');
          const data=await request('/api/remote');
          if(this.sequence!==seq)return;
          const fetched=data.fetch?.status==='done'&&this.fetching?.status!=='done';
          const imported=data.plans.some(p=>p.kind==='pull'&&p.status==='done'&&
            !this.plans.some(old=>old.id===p.id&&old.status==='done'&&old.lastOk===p.lastOk));
          if((fetched||imported)&&!manual)await this.refresh();
          if(this.sequence!==seq)return;
          this.info=data;this.stale='';
          if(manual)this.notice='已刷新外部备份状态。';
        }catch(e){
          if(this.sequence===seq)this.stale='无法更新状态。'+e.message
        }finally{
          if(this.sequence===seq){this.reading=false;this.schedule()}
        }
      },
      switchTo(key){
        this.tab=key;this.notice='';
        if(key==='recover')this.resetPoints()
      },
      resetPoints(){
        this.listing++;this.points=null;this.lookupError='';this.checking=false
      },
      async findPoints(){
        const store=this.recoveryStore;
        if(!store||!this.path||this.checking)return;
        this.resetPoints();this.checking=true;
        const seq=this.listing;
        try{
          const data=await request('/api/remote',{store:store.id,rev:store.rev,path:this.path,op:'points'});
          if(this.listing===seq)this.points=data.points
        }catch(e){if(this.listing===seq)this.lookupError=e.message}
        finally{if(this.listing===seq)this.checking=false}
      },
      show(dialog,origin=null,op=''){
        if(this.dialog||this.busy||!this.info||this.stale)return;
        // Freeze the reviewed revision, paths and object identifiers. A late
        // read must not change the target while a confirmation is open.
        this.sequence++;clearTimeout(this.timer);this.reading=false;
        this.dialog=dialog;this.origin=origin;this.notice=this.problem='';
        this.consent=this.review=false;
        if(dialog==='store')this.draft=origin?{...copy(storeFields,origin),password:''}:blankStore('local');
        else if(dialog==='plan')this.draft=origin?copy(planFields,origin):blankPlan();
        else if(dialog==='fetch')this.draft={action:'remoteFetch',store:this.storeId,rev:this.recoveryStore.rev,path:this.path,point:origin.name};
        else if(dialog==='control')this.draft={action:'remoteControl',id:origin.id,rev:origin.rev,op};
        else if(dialog==='forget')this.draft={action:'remoteForget',id:origin.id,rev:origin.rev};
        else if(dialog==='clear')this.draft={action:'remoteClear'};
        else this.draft={};
        this.focusModal()
      },
      focusModal(){
        this.$nextTick(()=>{
          if(this.dialog)openDriveDialog(this.$refs.box,['plan','store'].includes(this.dialog)&&!this.review?null:this.$refs.cancel)
        })
      },
      hide(committed=false){
        if(this.busy)return;
        this.$refs.box?.close();this.dialog='';this.origin=null;this.draft={};this.problem='';
        if(committed===true)this.schedule();
        else this.read()
      },
      preview(on){
        this.problem='';this.consent=false;this.review=on;this.focusModal()
      },
      payload(){
        if(this.dialog==='plan')return {action:'remotePlan',...this.draft,storeRev:this.currentStore.rev};
        if(this.dialog!=='store')return this.draft;
        const data={action:'remoteStore',...copy(storeFields,this.draft)};
        if(this.draft.forgetPassword&&sameEndpoint(this.origin,this.draft))data.password='';
        else if(this.draft.password)data.password=this.draft.password;
        else if(this.origin?.hasPassword&&!sameEndpoint(this.origin,this.draft))data.password='';
        return data
      },
      async submit(){
        if(this.busy||!this.command)return;
        if(this.dialog==='plan'&&!this.review){
          if(!this.currentStore){this.problem='请选择可用的外部存储。';return}
          this.preview(true);return
        }
        this.busy=true;this.problem='';
        const draft=this.draft;
        try{
          const queued=this.dialog==='fetch'||(this.dialog==='control'&&this.draft.op!=='delete');
          const success=queued?this.command+'请求已受理':this.command+'已完成';
          await this.run(this.payload(),draft,{label:this.command,success});
          if(!this.$el.isConnected)return;
          await this.read(false,true);
          if(!this.$el.isConnected)return;
          if(this.dialog==='plan')this.tab='tasks';
          if(this.dialog==='store')this.tab='stores';
          this.notice=this.dialog==='fetch'?'已提交取回请求。校验完成后会生成本机备份。':
            this.dialog==='control'?success+(queued?'，请查看任务状态。':'。'):
            this.dialog==='plan'&&draft.trigger==='manual'&&!draft.id?'已保存任务。点击“立即运行”开始备份。':this.command+'已完成。';
          this.busy=false;this.hide(true);
          this.$nextTick(()=>this.$refs.receipt?.focus())
        }catch(error){this.problem=error.message}
        finally{this.busy=false}
      }
    },
    template:`
    <div class="remote stack">
      <div class="line-between">
        <h2>外部备份</h2>
        <button class="link" @click="read(true)" :disabled="reading" :aria-busy="reading"><ic n="RefreshCw"></ic>刷新状态</button>
      </div>
      <div class="remote-tabs" role="group" aria-label="外部备份操作">
        <button v-for="(label,key) in tabs" :key="key" :data-setting="label" :aria-pressed="tab===key"
          @click="switchTo(key)">{{label}}</button>
        <button data-setting="新建任务" class="btn primary" :aria-disabled="!!stale||!info" @click="show('plan')">新建任务</button>
      </div>
      <div v-if="stale" class="notice" role="alert">{{stale}} <button class="link" :disabled="reading" @click="read(true)">重试</button></div>
      <div v-if="notice" ref="receipt" class="admin-tip" role="status" tabindex="-1">{{notice}}</div>
      <p v-if="!info&&!stale" role="status"><span class="wait-icon"></span> 正在读取外部备份…</p>
      <template v-if="info">
        <template v-if="tab==='tasks'">
          <p class="muted">只从来源写向目标。来源删除不会连带删除目标。主机依次运行任务，关闭网页或退出登录后继续。</p>
          <section v-if="!plans.length" class="panel card stack">
            <h3>{{stores.length?'还没有备份任务':'先选择备份放在哪里'}}</h3>
            <p v-if="!stores.length">可以使用主机上的独立目录、已挂载的共享，或连接 WebDAV、SFTP、SMB。</p>
            <p v-else>整站备份用于恢复所有账号，也可以只备份自己的文件，或把外部文件导入网盘。</p>
            <div class="actions"><button v-if="!stores.length" :disabled="!!stale" @click="show('store')">添加存储</button>
              <button v-else class="link" @click="switchTo('stores')">查看存储位置</button></div>
          </section>
          <section v-for="p in plans" :key="p.id" class="remote-task panel card stack" :data-plan="p.id">
            <div class="line-between"><h3>{{p.name}}</h3><span class="badge" :class="{warn:issue(p.status)}">{{statuses[p.status]}} · {{modes[p.mode]}}</span></div>
            <plan-summary :p="p" :store="store(p.store)" :local-path="pathOf(p.node)"></plan-summary>
            <div class="remote-progress" :class="{warn:issue(p.status)}">
              <div class="line-between">
                <strong>{{statuses[p.status]}}</strong>
                <span>{{p.kind==='site'?bytes(p.done)+' / '+bytes(p.total):p.done+' / '+p.total+' 项'}}<span v-if="p.attempt"> · 重试 {{p.attempt}} / {{p.retries}}</span></span>
              </div>
              <progress v-if="active(p.status)&&p.total" :value="p.done" :max="p.total" aria-label="备份进度"></progress>
              <small v-if="p.reserved">上传空间暂占 {{bytes(p.reserved)}}，保存或停止后释放预留。</small>
              <p v-if="p.message">{{p.message}}</p>
              <small>上次执行 {{p.lastRun?stamp(p.lastRun):'无'}} · 最近成功 {{p.lastOk?stamp(p.lastOk):'无'}} · 下次执行 {{p.next?stamp(p.next):'未安排'}}</small>
            </div>
            <p v-if="!store(p.store)?.authorized" class="notice">请先在“管理存储”核对原位置并重新授权。{{p.kind==='site'?'恢复后的计划不能接管原目录。继续整站备份时请新建任务并选择新目录。':''}}</p>
            <div class="actions">
              <button class="btn soft" :disabled="!!stale||p.mode!=='on'||active(p.status)||!store(p.store)?.authorized"
                @click="show('control',p,'run')">{{actionTitle(p,'run')}}</button>
              <button v-if="p.mode==='on'" :disabled="!!stale||p.status==='stopping'" @click="show('control',p,'pause')">暂停任务</button>
              <button v-else :disabled="!!stale||p.status==='stopping'||!store(p.store)?.authorized" @click="show('control',p,'resume')">{{actionTitle(p,'resume')}}</button>
              <button :disabled="!!stale||p.status==='stopping'||!(active(p.status)||issue(p.status))" @click="show('control',p,'stop')">停止本次</button>
              <button :disabled="!!stale||active(p.status)" @click="show('plan',p)">编辑任务</button>
              <button :disabled="!!stale||p.mode==='off'||p.status==='stopping'" @click="show('control',p,'off')">关闭任务</button>
              <button class="link danger" :disabled="!!stale||active(p.status)" @click="show('control',p,'delete')">删除任务</button>
            </div>
          </section>
        </template>
        <template v-else-if="tab==='stores'">
          <section class="panel card stack">
            <div class="line-between"><h3>存储位置 · {{stores.length}}</h3>
              <button class="btn primary" :disabled="!!stale" @click="show('store')">添加存储</button>
            </div>
            <div v-for="s in stores" :key="s.id" class="remote-store stack">
              <div class="line-between"><strong>{{s.name}}</strong>
                <span class="badge">{{storage[s.kind]}} · {{s.readOnly?'只读':'读写'}}</span></div>
              <p>{{address(s)}}<small v-if="s.user"> · {{s.user}} · {{s.hasPassword?'已保存密码':'未保存密码'}}</small></p>
              <p v-if="!s.authorized" class="notice">尚未授权，请核对位置后重新授权。</p>
              <small v-if="takingFrom(s)">正在从此处取回备份。取回完成或停止后才能移除存储。</small>
              <small v-if="plans.some(p=>p.store===s.id)">关联任务 {{plans.filter(p=>p.store===s.id).map(p=>p.name).join('、')}}。删除这些任务后才能移除存储。</small>
              <div class="actions">
                <button :disabled="!!stale||!s.authorized" @click="show('test',s)">测试连接</button>
                <button :disabled="!!stale" @click="show('store',s)">{{s.authorized?'编辑存储':'重新授权'}}</button>
                <button class="link danger" :disabled="!!stale||used(s)" @click="show('forget',s)">移除存储</button>
              </div>
            </div>
          </section>
          <details class="panel card" :open="!info.helper&&!stores.length">
            <summary>网络助手 · {{info.helper?'已安装':'未安装'}}</summary>
            <p>WebDAV、SFTP 和 SMB 需要网络助手。本地或已挂载目录可以直接使用。</p>
            <p>在仓库运行 <code>python3 repo.py helper --install</code>，默认安装到 dist 下的 helpers 目录。程序在其他目录时，请追加 <code>--directory 程序目录</code>。安装后刷新状态即可。</p>
          </details>
        </template>

        <template v-else-if="tab==='recover'">
          <section v-if="fetching" class="panel card stack">
            <div class="line-between"><h3>最近取回</h3><span class="badge">{{statuses[fetching.status]}}</span></div>
            <p v-if="fetching.point">{{store(fetching.store)?.name||'已移除的存储'}} / {{fetching.path}} / {{fetching.point}}</p>
            <progress v-if="active(fetching.status)&&fetching.total" :value="fetching.done" :max="fetching.total" aria-label="取回进度"></progress>
            <p v-if="fetching.message" :class="{error:issue(fetching.status)}">{{fetching.message}}</p>
            <div v-if="fetching.status==='done'" class="actions">
              <button class="btn primary" @click="$emit('verify')">前往备份验证</button>
              <small>建议先演练，再按恢复步骤停机操作。</small>
            </div>
            <div v-else-if="active(fetching.status)" class="actions">
              <button :disabled="!!stale||fetching.status==='stopping'" @click="show('control',fetching,'stop')">停止本次</button>
            </div>
            <div v-else-if="issue(fetching.status)&&store(fetching.store)?.authorized" class="actions">
              <button :disabled="!!stale" @click="show('control',fetching,'run')">重试取回</button>
            </div>
          </section>
          <section class="panel card stack">
            <h3>查找恢复点</h3>
            <p class="muted">无需原任务。添加原存储后选择整站备份使用的专用目录，只读位置也可以取回。</p>
            <div v-if="!available.length"><button @click="switchTo('stores')">前往管理存储</button></div>
            <template v-else>
              <label>备份所在存储<select v-model.number="storeId" @change="path='';resetPoints()">
                <option disabled :value="0">请选择存储</option>
                <option v-for="s in available" :key="s.id" :value="s.id">{{s.name}}</option>
              </select></label>
              <template v-if="recoveryStore">
                <small>{{address(recoveryStore)}}</small>
                <external-browser :key="recoveryStore.id+'-'+recoveryStore.rev" :store="recoveryStore"
                  purpose="points" :bytes="bytes" @choose="path=$event.path;resetPoints()"></external-browser>
                <label>恢复点专用目录<input v-model="path" @input="resetPoints" placeholder="例如 Drive/site"></label>
                <div class="actions">
                  <button :disabled="!path||checking||!!stale" @click="findPoints">
                    <span v-if="checking" class="wait-icon"></span>{{checking?'正在查找…':'查找恢复点'}}
                  </button>
                  <p role="alert" v-if="lookupError" class="error">{{lookupError}}</p>
                </div>
                <p role="status" v-if="points&&!points.length">没有找到恢复点，请核对存储和专用目录。</p>
                <div v-for="point in points" :key="point.name" class="line-between remote-store">
                  <div><strong>{{point.created?stamp(point.created):'时间未知'}} · {{bytes(point.bytes)}}</strong>
                    <p>程序版本 {{point.version}}</p><small>{{point.name}}</small>
                    <p v-if="point.error" class="error">{{point.error}}</p></div>
                  <button :disabled="!!stale||!!point.error||active(fetching?.status)" @click="show('fetch',point)">取回到本机</button>
                </div>
              </template>
            </template>
          </section>
        </template>
        <section v-else class="panel card stack">
          <div class="line-between"><h3>最近 {{history.length}} 条记录</h3>
            <button class="danger" :disabled="!!stale||!history.length" @click="show('clear')">清空运行记录</button>
          </div>
          <p v-if="!history.length" class="muted">暂无外部备份运行记录。</p>
          <div v-for="r in history" class="remote-store" :key="r.id">
            <div class="line-between"><strong>{{r.name}} · {{statuses[r.status]||r.status}}</strong>
              <small>{{stamp(r.created)}}</small></div>
            <p :class="{error:issue(r.status)}">{{r.message}}</p>
          </div>
        </section>
      </template>

      <dialog ref="box" class="remote-dialog" aria-labelledby="remote-heading" @cancel.prevent="hide">
        <form v-if="dialog" @submit.prevent="submit" :aria-busy="busy">
          <div class="line-between"><h2 id="remote-heading">{{heading}}</h2>
            <button type="button" class="icon-btn" @click="hide" :disabled="busy" aria-label="关闭"><ic n="X"></ic></button>
          </div>
          <fieldset class="remote-fields stack" :disabled="busy">
            <store-editor v-if="dialog==='store'" :draft="draft" :store="origin" :locked="!!locked" :helper="info.helper"></store-editor>
            <template v-else-if="dialog==='test'">
              <strong>{{origin.name}} · {{address(origin)}}</strong>
              <external-browser :store="origin" purpose="test" :bytes="bytes"></external-browser>
            </template>
            <template v-else-if="dialog==='plan'">
              <template v-if="review||showPlan">
                <h3>{{draft.name}} · {{kinds[draft.kind]}}</h3>
                <plan-summary :p="draft" :store="currentStore" :local-path="pathOf(draft.node)"></plan-summary>
              </template>
              <plan-editor v-if="!review" :draft="draft" :stores="stores" :nodes="nodes" :bytes="bytes" :path-of="pathOf"></plan-editor>
              <template v-else>
                <p v-if="draft.kind==='site'" class="notice">所有账号的备份内容未加密。仅写入可信位置。本机暂存和外部存储需要足够的磁盘空间，不占个人配额。</p>
                <template v-else>
                  <p v-if="draft.kind==='pull'">写入本人文件空间，占用个人配额。{{draft.policy==='replace'?'按版本规则保留旧内容，不能保留时会停止。':'轮换时旧副本进入回收站，仍占配额。'}}</p>
                  <p v-else>写入外部存储，不另占个人配额。目标是可直接读取的普通文件，仅备份当前版本。</p>
                  <p v-if="draft.folder">{{draft.policy==='copies'?'内容有变化时生成完整目录副本。':'文件夹会逐项保存。中途停止时，已完成的项目保留。'}}</p>
                  <p v-if="draft.policy==='replace'&&!takeover">仅更新本任务上次写入后未被修改的目标。</p>
                  <label v-if="takeover" class="notice"><input required type="checkbox" v-model="consent">允许本任务在每次运行时{{draft.folder?'合并同名目录，':''}}接管并覆盖目标已有或被修改的同名文件{{draft.kind==='push'?'，外部旧内容可能无法找回':'，原内容保留为历史版本'}}。</label>
                </template>
                <p class="notice" v-if="draft.keep&&(draft.kind==='site'||draft.policy==='copies')">成功后仅轮换本任务可核对的旧副本。{{draft.kind==='pull'?'超出上限的旧副本移入回收站。':'超出上限的旧副本会从外部存储永久删除。'}}</p>
                <p>来源删除不连带删除目标。{{draft.mode!=='on'?'保存后保持'+modes[draft.mode]+'。':draft.trigger==='manual'?'保存后请手动运行。':'保存后由主机自动执行，关闭网页仍继续。'}}</p>
              </template>
            </template>
            <template v-else-if="dialog==='control'">
              <strong>{{origin.name}}</strong>
              <plan-summary v-if="origin.kind!=='fetch'" :p="origin" :store="store(origin.store)" :local-path="pathOf(origin.node)"></plan-summary>
              <template v-if="origin.kind==='fetch'">
                <p>{{store(origin.store)?.name}} / {{origin.path}} / {{origin.point}}</p>
                <p>{{draft.op==='stop'?'停止本次取回，外部恢复点保留。':'从外部重新读取并校验，成功后会在本机生成完整 ZIP。'}}</p>
              </template>
              <p v-else-if="draft.op==='run'">提交后由主机排队执行。关闭网页不会中断任务。</p>
              <p v-else>{{effects[draft.op]}}</p>
              <p v-if="takeover&&['run','resume'].includes(draft.op)" class="notice">当前设置允许接管并覆盖目标已有或修改过的同名文件。</p>
              <p v-if="active(origin.status)&&['off','pause','stop'].includes(draft.op)" class="notice">正在传输的内容可能需要等待。已保存的内容不会被撤回。</p>
            </template>
            <template v-else-if="dialog==='fetch'">
              <p>{{currentStore.name}} / {{draft.path}} / {{origin.name}}</p>
              <strong>{{stamp(origin.created)}} · {{bytes(origin.bytes)}} · 版本 {{origin.version}}</strong>
              <p>从外部读取并校验，在本机备份目录生成完整 ZIP。请确认磁盘空间足够。当前站点和外部恢复点都保留。</p>
            </template>
            <p v-else-if="dialog==='forget'">移除“{{origin.name}}”的连接和本机保存的凭据。外部文件与备份保留，之后可重新添加位置。</p>
            <p v-else-if="dialog==='clear'">永久清空所有外部备份运行记录。任务、计划、存储位置和已备份内容不受影响。</p>
          </fieldset>
          <p v-if="problem" ref="problem" class="error" tabindex="-1" role="alert">{{problem}}</p>
          <footer>
            <button type="button" :disabled="busy" ref="cancel" @click="hide">{{dialog==='test'?'完成':'取消'}}</button>
            <button v-if="review" type="button" :disabled="busy" @click="preview(false)">返回修改</button>
            <button v-if="command" type="submit" class="btn stable-action" :class="destructive?'danger':'primary'" :disabled="busy">
              <span :aria-hidden="busy">{{command}}</span>
              <span :aria-hidden="!busy" role="status"><span v-if="busy" class="wait-icon"></span>处理中…</span>
            </button>
          </footer>
        </form>
      </dialog>
    </div>`
  }
})();
