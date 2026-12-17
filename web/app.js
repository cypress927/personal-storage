'use strict';
const nav = [
  ['files', 'Folder', '我的文件'], ['photos','Image','照片空间'], ['recent', 'Clock', '最近使用'],
  ['favorites', 'Star', '收藏'], ['shares', 'Link', '分享管理'],
  ['trash', 'Trash2', '回收站'], ['tasks', 'ListChecks', '任务与记录'],
  ['space', 'HardDrive', '空间'], ['settings', 'SlidersHorizontal', '个人设置'],
  ['library','FolderOpen','整理与查找']
];
const labels = {
  ...window.jobLabels,indexPause:'调整索引暂停状态',indexRetry:'安排索引重试',
  photoTransfer:'跨空间整理',photoAlbum:'更新相册',photoMeta:'更新拍摄信息',photoPerson:'更新人物',photoFace:'更新人物标记',livePair:'保存实况照片',
  collShare:'创建分享链接',collVersion:'保存版本设置',collClean:'清理历史版本',collRevoke:'批量撤销链接',
  batchRename:'批量重命名',ensurePaths:'准备导入目录',clearTrend:'清空容量趋势',autoPurge:'自动清理回收站',
  recycleRule:'保存自动清理规则',lanShare:'更新局域网分享',
  mkdir:'新建文件夹', mkdirTree:'上传文件夹', rename:'重命名', move:'移动', copy:'复制', trash:'移入回收站',
  restore:'恢复', purge:'彻底删除', purgeAll:'清空回收站', share:'创建分享链接',
  versions:'历史版本', restoreVersion:'恢复为当前版本', deleteVersion:'删除历史版本',
  description:'编辑描述',tags:'编辑标签',favorite:'更新收藏', pauseShare:'更新分享状态', revokeShare:'撤销链接',
  saveUpload:'保存文件', cancelUpload:'放弃上传', clearRecords:'清除已完成记录',
  resetPrefs:'重置偏好', password:'修改密码', more:'文件操作', profile:'账号菜单',
  prefs:'更新偏好', defer:'加入待处理',discardPlan:'取消计划',
  createUpload:'创建上传任务',extendUpload:'延长断点',retryUpload:'重新申请空间',finishUpload:'校验上传'
};
const navText = Object.fromEntries(nav.map(([k,,title])=>[k,title]));
// Native autofocus may scroll directly to a footer or retain the offset of
// the last form. Start at the title when the intended focus is out of view.
function openDriveDialog(box, preferred) {
  if (!box) return;
  if (!box.open) box.showModal();
  box.scrollTop = 0;
  box.scrollLeft = 0;
  const target = preferred || box.querySelector('[autofocus]') || document.activeElement;
  const heading = box.querySelector('h2');
  if (heading && (!box.contains(target) || target === box ||
      target.getBoundingClientRect().bottom > box.getBoundingClientRect().bottom)) {
    heading.tabIndex = -1;
    heading.focus({preventScroll:true});
  } else if (box.contains(target)) {
    target.focus({preventScroll:true});
  }
}
const fileType = f => {
  const ext = f?.name.split('.').pop().toLowerCase();
  if(f?.folder)return 'folder';
  for(const [type, exts] of Object.entries({
    image:['png','gif','webp','jpeg','jpg','bmp'], video:['mp4','webm'],audio:['mp3','wav','ogg'],
    pdf:['pdf'],text:['txt','md','log','csv','json'],sheet:['xlsx','xls','ods'],
    archive:['zip','tar','rar','gz','7z']
  })) if(exts.includes(ext))return type;
  return 'file';
};
const asBytes = n => {
  if(!n)return '0 B';
  const i=Math.min(Math.floor(Math.log10(n)/3),5);
  return Number((n/1000**i).toFixed(2))+' '+['B','KB','MB','GB','TB','PB'][i];
};
const personalSettings = {
  recents:'记录最近使用', recent:'清空最近使用', grid:'文件视图', details:'自动显示详情栏', reduceMotion:'界面动效',
  uploadLimit:'上传限速', progress:'上传进度提示', shareReminders:'分享到期提醒', warnAt:'配额提醒',
  playback:'记录播放进度', positions:'清空播放进度', export:'导出个人数据', password:'修改密码', reset:'重置偏好'
};
const app=Vue.createApp({
  mixins:[ClientMixin,FeedbackMixin,SelectionMixin,UploadsMixin,window.DriveSearch,window.LibraryMixin,window.CollectionsMixin,window.PortableMixin,window.SpacesMixin,window.PhotoQueueMixin],
  data:()=>({
    nav, labels, mobile:[nav[0],nav[6],nav[7],['more','Menu','更多']],
    page:'files',folder:0,busy:false,query:'',sortBy:'modified',
    personalSettings,prefsWrite:null,mode:'',modalError:'',target:null,form:{},category:0,
    publicToken:location.hash.match(/^#share\/([a-zA-Z0-9_-]+)$/)?.[1]
  }),
  computed:{
    drive(){return this},
    grid(){return this.prefs.grid||false},
    balance(){return this.user.quota-this.user.used-this.user.reserved},
    free(){return Math.max(0,this.balance)},
    title(){return this.searching?'搜索结果':(this.page==='files'&&this.folder?this.map[this.folder]?.name:navText[this.page]||'更多')},
    settingsMatches(){
      const q=this.query.trim().toLowerCase();
      if(!q||this.filter||this.spaceScope!=='all'||this.lifeScope!=='active'||this.scopeId)return [];
      const sections={
        '个人设置':Object.values(personalSettings),
        '空间':['文件空间自动清理规则','照片空间自动清理规则','容量趋势','按目录分析'],
        '整理与查找':['常用位置','保存的视图','重复文件报告','相似图片'],
        '维护计划':['增量校验','定期巡检','计划备份','备份差异检查','恢复演练','升级检查','健康报告'],
        '系统设置':[...window.siteSettingTitles,'访问范围','恢复默认值'],
        '账号与配额':['添加账号','停用账号','删除账号','重置密码'],
        '存储维护':['检查与清理','整理已有重复内容','校验文件内容','重建文字索引','清除文字索引','删除旧实例副本'],
        '备份与迁移':['创建备份','删除备份','恢复','迁移'],
        '后台索引':['索引资源设置','暂停全部索引','并行处理','分析内存预算','失败后自动重试'],'概览':['安全停机'],'照片索引':['人脸','场景与物体','语义搜索','地理位置','缩略图','照片分析模型']
      };
      return Object.entries(sections).filter(([s])=>['个人设置','空间','整理与查找'].includes(s)||this.user.admin)
        .flatMap(([s,entries])=>[s,...entries].filter(v=>v.includes(q)||
          (v===personalSettings.reduceMotion&&'减少动态效果'.includes(q))).map(v=>({section:s,title:v})));
    },
    emptyText(){return {files:'文件夹是空的',trash:'回收站是空的',favorites:'还没有收藏的文件',recent:this.prefs.recents?'还没有最近使用的文件':'记录最近使用已关闭，可在个人设置开启'}[this.page]},
    stats(){
      const sum=fn=>this.s.nodes.reduce((acc,f)=>acc+fn(f),0);
      return [{title:'当前文件',size:sum(f=>f.trash?0:f.size)},
        {title:'历史版本',size:sum(f=>f.trash?0:f.history)},
        {title:'回收站',size:sum(f=>f.trash?f.size+f.history:0)},{title:'上传空间',size:this.user.reserved}];
    },
    spaceRows(){
      const n=this.category;
      const size=f=>n===2?this.totalSize(f):n===1?f.history:f.size;
      return this.s.nodes.filter(f=>n===2?f.id===f.trash:!f.trash&&!f.folder&&(n===0||f.history)).sort((a,b)=>size(b)-size(a))
    },
    modalTitle(){return this.mode==='purgeAll'?this.purgeTitle:this.mode==='cancelUpload'&&this.target?.status!=='ready'?'取消上传':labels[this.mode]},
    danger(){return ['trash','purge','purgeAll','cancelUpload'].includes(this.mode)},
    linksAffected(){return this.linkCount(this.form.items)}
  },
  methods:{
    bytes:asBytes, kind:fileType,
    stamp(t){return new Date(t*1000).toLocaleString('sv-SE').slice(0,16)},
    width(n){return {width:Math.min(100,100*n/this.user.quota)+'%'}},
    url(id,preview=false){return '/api/download?version='+id+(preview?'&preview=1':'')},
    link(token){return location.origin+'/#share/'+token},
    go(page,folder=0,push=true){
      if(this.$refs.main)this.$refs.main.scrollTop=0;
      this.close();this.resetRange();this.query='';this.filter=null;this.scopeId=0;this.problemsOnly=false;this.unselect();this.page=page;this.folder=folder;
      if(page==='tasks')this.refresh();
      if(push)history.pushState({page,folder},'',page==='files'&&!folder?'/':'#'+page+'/'+folder);
      document.title='云盘 · '+this.title;
    },
    navigate(){
      const [,page,folder]=location.hash.match(/^#(\w+)\/(\d+)$/)||[];
      const safe=navText[page]||page==='more'||(page==='admin'&&this.user?.admin);
      this.go(safe?page:'files',page==='files'&&this.map[folder]?.folder&&!this.map[folder].trash?+folder:0,false);
      if(this.page==='trash')this.trashScope=history.state?.trashScope||'all';
      const search=history.state?.driveSearch;
      if(search){this.page='files';this.folder=search.folder;this.restoreRange(search);this.scopeId=search.scopeId||0;this.query=search.query;this.filter=search.filter}
    },
    searchChange(){
      this.unselect();
      if(this.page==='photos'){this.searchOrigin='photos';this.spaceScope='photos';this.explicitSearch=true}
      if(this.page==='trash'){this.searchOrigin='trash';this.lifeScope='trash';this.spaceScope=this.trashScope;this.explicitSearch=true}
      if(this.page!=='files'){this.page='files';this.folder=0}
    },
    openSetting({section,title}){
      const page={'个人设置':'settings','空间':'space','整理与查找':'library'}[section];
      if(!page){
        this.go('admin');
        this.$nextTick(()=>this.$refs.admin?.go(section,['恢复','迁移'].includes(title)?title:undefined,title));
        return;
      }
      this.go(page);
      this.$nextTick(()=>{
        if(this.page===page)focusSetting(this.$refs.main.querySelector('.page-scroll'),title)
      })
    },
    enter(f){
      if(f.trash){this.selection=[f.id];this.mobileDetail=true;this.feedback('已打开回收项目详情',f.name);return}
      if(f.folder){this.go('files',f.id);this.feedback('已打开文件夹',f.name)}
      else if(f.photo){
        const hit=this.previewHit(f);
        if(this.searching)this.showLocation(f);
        else this.locate(f);
        this.$nextTick(()=>this.$refs.photos?.beginView(f,false,hit))
      }else this.portablePreview(f);
      if(this.prefs.recents)this.savePrefs({recent:[f.id,...(this.prefs.recent||[]).filter(i=>i!==f.id)].slice(0,100)},true)
    },
    download(f){if(f.live)return this.bundle([f]);location.href=this.url(f.current);this.feedback('已请求下载',f.name)},
    bundle(items=this.pickedRows){
      const form=document.createElement('form'),input=document.createElement('input');
      form.method='post';form.action='/api/export';form.target='_blank';
      input.type='hidden';input.name='items';
      input.value=JSON.stringify(items.map(({id,rev})=>({id,rev})));
      form.append(input);document.body.append(form);form.submit();form.remove();
      this.feedback('已请求打包下载',items.length+' 项')
    },
    // Automatic history and explicit settings share one revision. Serialize
    // page-local edits, retaining the server's conflict check across tabs.
    savePrefs(changes,quiet=false){
      const save=async()=>{
        const key=Object.keys(changes)[0];
        if(quiet&&((key==='recent'&&!this.prefs.recents)||(key==='positions'&&!this.prefs.playback)))return false;
        const detail=key==='recent'&&changes.recent.length?'最近使用':personalSettings[key];
        try{
          await this.run({action:'prefs',prefs:{...this.prefs,...changes},previous:this.prefs},
            null,{quiet,label:'保存个人设置',success:'个人设置已保存',detail});
          return true;
        }catch(e){
          if(quiet)this.error=(key==='recent'?'最近使用':'播放进度')+'未能保存。'+e.message;
          await this.refresh();
          return false;
        }
      };
      const pending=this.prefsWrite?this.prefsWrite.then(save):save();
      this.prefsWrite=pending;
      return pending.finally(()=>{if(this.prefsWrite===pending)this.prefsWrite=null})
    },
    setView(grid){if(this.grid!==grid)this.savePrefs({grid})},
    async favorite(f){
      if(this.pendingAction('favorite',f.id))return;
      try{await this.run({action:'favorite',id:f.id,rev:f.rev,value:!f.fav},null,
        {label:f.fav?'取消收藏':'收藏',success:f.fav?'已取消收藏':'已收藏',detail:f.name})}catch{}
    },
    async pauseShare(r){
      if(this.pendingAction('pauseShare',r.id))return;
      try{await this.run({action:'pauseShare',id:r.id,rev:r.rev,value:!r.paused},null,
        {label:r.paused?'恢复分享':'暂停分享',success:r.paused?'已恢复分享':'已暂停分享',detail:'链接 '+r.id})}catch{}
    },
    async defer(){
      if(this.busy)return;
      const d=this.form;
      this.busy=true;
      try{
        if(d.items.length>1){
          await this.run({action:'jobDefer',op:this.mode,parent:d.parent,
            items:d.items.map(n=>({id:n.id,rev:n.rev,name:n.name}))},d);
        }else{
          const n=d.items[0];
          await this.run({action:'defer',op:this.mode,id:n.id,rev:n.rev,parent:d.parent,
            name:d.name,plan:d.plan},d)
        }
        this.close();this.feedback('已留在任务与记录','原文件未改变')
      }catch(e){this.fail(e)}finally{this.busy=false}
    },
    resumePlan(p){
      const f=this.map[p.node];
      if(!f){this.error='原项目已移除，请刷新';return}
      this.open(p.action,f);
      Object.assign(this.form,{parent:p.parent,name:p.name,plan:p.id});
      if(f.rev!==p.rev)this.modalError='原项目已变化，请核对当前项目“'+f.name+'”及目标位置后再决定。'
    },
    async discardPlan(p){try{await this.run({action:'discardPlan',id:p.id})}catch{}},
    undo(r){
      const f=this.map[r.undo.id];
      if(!f||f.rev!==r.undo.rev||f.trash){this.error='文件状态已变化，请刷新并核对';return}
      this.open(r.action,f);
      Object.assign(this.form,{parent:r.undo.oldParent,name:r.undo.oldName,undo:true});
    },

    open(mode,item){
      const items=this.operationItems(mode,item);
      const f=item||(items.length===1?items[0]:null);
      this.mode=mode;this.modalError='';this.target=f;
      // Read source and destination revisions from the same snapshot, even
      // if returning to this tab triggers a refresh during confirmation.
      const parent=['mkdir','mkdirTree'].includes(mode)?this.folder:f?.parent||0;
      this.form={items,snapshot:this.map,parent,name:f?.name||'',
        restoreOriginal:mode==='restore'&&items.length>1,tags:f?.tags||'',description:f?.description||''};
      if(mode==='saveUpload')Object.assign(this.form,this.uploadForm(f));
      if(mode==='purge'||mode==='purgeAll')this.estimatePurge();
      this.$nextTick(()=>{if(this.mode)openDriveDialog(this.$refs.modal)})
    },
    async estimatePurge(){
      const form=this.form;
      if(form.estimating)return;
      form.estimating=true;this.modalError='';
      try{form.estimate=await send({action:'purgePreview',ids:form.items.map(i=>i.id)})}
      catch(e){if(this.form===form)this.modalError=e.message}
      finally{form.estimating=false}
    },
    close(){
      this.$refs.modal?.close();this.mode='';this.modalError='';this.form={};
    },
    async submit(){
      if(this.busy||this.syncing)return;
      if(['purge','purgeAll'].includes(this.mode)&&!this.form.estimate)return;
      this.busy=true;this.modalError='';
      const a=this.mode,f=this.target,d=this.form;
      try{
        if(a==='password'){
          await this.run({action:a,password:d.password,current:d.current},d)
        }else if(a==='resetPrefs'){
          await this.run({action:'prefs',prefs:{},previous:this.prefs},d,{label:'重置偏好',success:'个人偏好已重置'})
        }else if(a==='clearRecords'){
          await this.run({action:a},d)
        }else if(a==='saveUpload'){
          await this.saveReady(f,d)
        }else if(a==='cancelUpload'){
          await this.run({action:a,id:f.id,rev:f.rev},d,{label:this.modalTitle,detail:f.name})
        }else if(a==='mkdir'){
          await this.run({action:a,name:d.name,parent:d.parent,parentRev:d.snapshot[d.parent]?.rev||0},d)
        }else if(a==='mkdirTree'){
          await this.uploadFolder(d)
        }else if(a==='tags'||a==='description'){
          await this.run({action:a,id:f.id,rev:f.rev,[a]:d[a]},d,{detail:f.name})
        }else{
          await window.submitFileOperation(this,a,d)
        }
        if(this.form!==d)return;
        this.close()
      }catch(e){this.modalError=e.message}
      finally{this.busy=false}
    }
  },
  watch:{
    modalError(message){
      if(message)this.$nextTick(()=>this.$refs.actionError?.focus())
    }
  },
  async mounted(){
    document.getElementById('drive').addEventListener('click',acknowledgeClick,true);
    if(this.publicToken)return;
    await this.refresh();if(this.user)this.navigate();
    window.addEventListener('popstate',()=>{if(this.user)this.navigate()});
    window.addEventListener('keydown',e=>{
      if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'&&!this.mode){
        e.preventDefault();this.$refs.search?.focus()
      }
    });
    document.addEventListener('visibilitychange',async()=>{
      if(document.visibilityState==='visible'&&this.user){
        this.syncing=true;await this.refresh();this.syncing=false
      }
    })
  }
});
for(const [name,component] of Object.entries({
  'photo-library':window.PhotoLibrary,'space-dialog':window.SpaceDialog,
  'background-panel':window.BackgroundPanel,
  'photo-settings':window.PhotoSettings,'photo-tasks':window.PhotoTasks,
  'library-page':window.LibraryPage,'library-panel':window.LibraryPanel,'intake-panel':window.IntakePanel,
  'space-analysis':window.SpaceAnalysis,'task-tools':window.TaskTools,'drive-options':window.DriveOptions,
  'access-panel':window.AccessPanel,'operations-panel':window.OperationsPanel,'portable-panel':window.PortablePanel,
  'collections-panel':window.CollectionsPanel,'shares-page':window.SharesPage,'public-share':window.PublicShare
}))app.component(name,component);
app.component('drive-feedback',DriveFeedback);
app.component('search-filters',window.SearchFilters);
app.component('mark-hits',window.MarkHits);
app.component('file-tasks',window.FileTasks);
app.component('admin-panel',window.AdminPanel);
app.component('ic',{props:['n'],render(){
  return Vue.h('svg',{class:'icon',viewBox:'0 0 24 24','aria-hidden':true},
    (window.icons[this.n]||[]).map(([name,attrs])=>Vue.h(name,attrs)))
}});
app.component('brand',{template:'<div class="brand"><svg class="logo" viewBox="0 0 38 38" aria-hidden="true"><rect fill="#087f70" width="38" height="38" rx="11"/><path fill="#fff" d="M11 28a6.2 6.2 0 0 1-1.6-12.2 9.4 9.4 0 0 1 18.3.7A5.8 5.8 0 0 1 27 28Z"/><path d="M10 25q4-6 9-3t9-3q-2 7-10 7Z" fill="#31aa98"/></svg>云盘</div>'});
app.component('file-icon',{props:['file'],computed:{
  type(){return fileType(this.file)},
  color(){return {audio:'#935abc',video:'#7867bb',image:'#159b90',pdf:'#d8554e',sheet:'#288e60',archive:'#d79540'}[this.type]||'#4884c8'},
  glyph(){return {audio:'Music',video:'Video',image:'Image',pdf:'FileText',sheet:'FileSpreadsheet',archive:'Archive'}[this.type]||'FileText'}
},template:'<svg v-if="file.folder" class="file-icon" viewBox="0 0 34 34"><path fill="#DB932E" d="M1 7q0-3 3-3h9l4 4h13q3 0 3 3v15q0 3-3 3H4q-3 0-3-3Z"/><rect x="4" y="10" width="26" height="5" rx="1.5" fill="#FFF8ED"/><rect y="12" width="34" height="18" rx="3.5" fill="#f9bf56"/></svg><span v-else class="file-icon doc-icon" :style="{color:color}"><ic :n="glyph"></ic></span>'});
app.mount('#drive');
