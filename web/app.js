'use strict';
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
  saveUpload:'保存文件', keepInLibrary:'仅保留在媒体库', cancelUpload:'放弃上传', clearRecords:'清除已完成记录',
  resetPrefs:'重置偏好',clearRecent:'清空最近使用',clearPlayback:'清空播放进度',profileData:'更新个人资料',imports:'导入方式',batchMore:'所选项目',removeView:'移除视图', password:'修改密码', more:'文件操作', profile:'账号菜单',
  prefs:'更新偏好', defer:'加入待处理',discardPlan:'取消计划',
  createUpload:'创建上传任务',extendUpload:'延长断点',retryUpload:'重新申请空间',finishUpload:'校验上传'
};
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
    image:['png','gif','webp','jpeg','jpg','bmp','heic','heif'], video:['mp4','webm','mov','m4v','mkv','avi'],audio:['mp3','wav','ogg'],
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
const app=Vue.createApp({
  mixins:[NavigationMixin,PreferencesMixin,ClientMixin,FeedbackMixin,SelectionMixin,UploadsMixin,window.DriveSearch,window.VisualMixin,window.LibraryMixin,window.CollectionsMixin,window.PortableMixin,window.SpacesMixin,window.PhotoQueueMixin],
  data:()=>({
    labels,busy:false,sortBy:'modified',mode:'',modalError:'',target:null,form:{},category:'files',
    publicToken:location.hash.match(/^#share\/([a-zA-Z0-9_-]+)$/)?.[1]
  }),
  computed:{
    drive(){return this},
    grid(){return this.prefs.grid||false},
    balance(){return this.user.quota-this.user.used-this.user.reserved},
    free(){return Math.max(0,this.balance)},
    emptyText(){return {files:'文件夹是空的',trash:'回收站是空的',favorites:'还没有收藏的文件',recent:this.prefs.recents?'还没有最近使用的文件':'记录最近使用已关闭，可在个人设置开启'}[this.page]},
    usage(){
      // Read each logical reference once. A recycled folder and every
      // descendant share a trash root, even when the content is deduplicated.
      const usage={
        files:{id:'files',title:'当前文件',size:0,rows:[]},
        photos:{id:'photos',title:'媒体空间',size:0,rows:[]},
        versions:{id:'versions',title:'历史版本',size:0,rows:[]},
        trash:{id:'trash',title:'回收站',size:0,rows:[]},
        uploads:{id:'uploads',title:'上传空间',size:this.user.reserved}
      };
      const add=(group,f,size)=>{group.size+=size;group.rows.push({f,size})};
      const recycled=new Map();
      for(const f of this.s.nodes){
        if(f.trash){
          recycled.set(f.trash,(recycled.get(f.trash)||0)+f.size+f.history)
        }else if(!f.folder){
          add(f.photo?usage.photos:usage.files,f,f.size);
          if(f.history)add(usage.versions,f,f.history)
        }
      }
      for(const [id,size] of recycled)add(usage.trash,this.map[id],size);
      return usage
    },
    stats(){return Object.values(this.usage)},
    spaceRows(){return [...this.usage[this.category].rows].sort((a,b)=>b.size-a.size)},
    canDefer(){
      return ['move','rename','copy','restore'].includes(this.mode)&&!this.form.restoreOriginal&&!this.target?.photo&&!this.form.pendingJob
    },
    modalTitle(){return this.mode==='purgeAll'?this.purgeTitle:this.mode==='cancelUpload'&&this.target?.status!=='ready'?'取消上传':labels[this.mode]},
    danger(){return ['trash','purge','purgeAll','cancelUpload','removeView','clearRecent','clearPlayback','clearRecords'].includes(this.mode)},
    linksAffected(){return this.linkCount(this.form.items)}
  },
  methods:{
    bytes:asBytes, kind:fileType,
    stamp(t){return new Date(t*1000).toLocaleString('sv-SE').slice(0,16)},
    width(n){return {width:Math.min(100,100*n/this.user.quota)+'%'}},
    url(id,preview=false){return '/api/download?version='+id+(preview?'&preview=1':'')},
    link(token){return location.origin+'/#share/'+token},
    enter(f){
      if(f.trash){this.selection=[f.id];this.mobileDetail=true;this.feedback('已打开回收项目详情',f.name);return}
      if(f.folder){this.rememberSearch();this.go('files',f.id);this.feedback('已打开文件夹',f.name)}
      else if(f.photo&&!f.photo.video){
        const hit=this.previewHit(f);
        if(this.$refs.photoPreview)this.$refs.photoPreview.beginView(f,false,hit);
        else{this.locate(f);this.$nextTick(()=>this.$refs.photos?.beginView(f,false,hit))}
      }else this.portablePreview(f);
      if(this.prefs.recents)this.rememberFile(f.id)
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
        this.close();this.feedback(d.plan?'计划已更新':'已留在任务与记录','文件任务 · 原文件未改变')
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
      if(['resetPrefs','removeView','clearRecent','clearPlayback'].includes(mode))this.form.previous=this.prefs;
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
        }else if(['resetPrefs','removeView','clearRecent','clearPlayback'].includes(a)){
          await this.applyPreferenceAction(a,d,f)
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
  'visual-picker':window.VisualPicker,'photo-library':window.PhotoLibrary,'space-dialog':window.SpaceDialog,
  'background-panel':window.BackgroundPanel,
  'photo-settings':window.PhotoSettings,'photo-tasks':window.PhotoTasks,
  'task-center':TaskCenter,'personal-options':PersonalOptions,'library-page':window.LibraryPage,'library-panel':window.LibraryPanel,'intake-panel':window.IntakePanel,
  'space-analysis':window.SpaceAnalysis,
  'access-panel':window.AccessPanel,'operations-panel':window.OperationsPanel,'remote-panel':window.RemotePanel,'portable-panel':window.PortablePanel,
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
