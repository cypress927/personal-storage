'use strict';
const nav = [
  ['files', 'Folder', '我的文件'], ['photos','Image','照片空间'], ['recent', 'Clock', '最近使用'],
  ['favorites', 'Star', '收藏'], ['shares', 'Link', '分享管理'],
  ['trash', 'Trash2', '回收站'], ['tasks', 'ListChecks', '任务与记录'],
  ['space', 'HardDrive', '空间'], ['settings', 'SlidersHorizontal', '个人设置'],
  ['library','FolderOpen','整理与查找']
];
const labels = {
  ...window.jobLabels,indexPause:'调整索引暂停状态',indexRetry:'安排索引重试',indexLimits:'保存索引资源设置',photoSettings:'更新照片索引设置',photoClear:'清除照片索引',photoRebuild:'重建照片索引',photoTransfer:'跨空间整理',photoAlbum:'更新相册',photoMeta:'更新拍摄信息',photoPerson:'更新人物',photoFace:'更新人物标记',livePair:'保存实况照片',
  collShare:'创建分享链接',collVersion:'保存版本设置',collClean:'清理历史版本',collRevoke:'批量撤销链接',
  batchRename:'批量重命名',ensurePaths:'准备导入目录',clearTrend:'清空容量趋势',autoPurge:'自动清理回收站',
  recycleRule:'保存自动清理规则',lanShare:'更新局域网分享',
  mkdir:'新建文件夹', mkdirTree:'上传文件夹', rename:'重命名', move:'移动', copy:'复制', trash:'移入回收站',
  restore:'恢复', purge:'彻底删除', purgeAll:'清空回收站', share:'创建分享链接',
  versions:'历史版本', restoreVersion:'恢复为当前版本', deleteVersion:'删除历史版本',
  description:'编辑描述',rebuildIndex:'重建文字索引',clearIndex:'清除文字索引',tags:'编辑标签',favorite:'更新收藏', pauseShare:'更新分享状态', revokeShare:'撤销链接',
  saveUpload:'保存文件', cancelUpload:'放弃上传', clearRecords:'清除已完成记录',
  resetPrefs:'重置偏好', password:'修改密码', more:'文件操作', profile:'账号菜单',
  link:'分享链接', preview:'预览', prefs:'更新偏好', adminSettings:'更新系统设置',defer:'加入待处理',discardPlan:'取消计划',
  maintenance:'检查与清理',backup:'创建备份',deleteBackup:'删除备份',deletePrevious:'删除旧实例副本',
  addUser:'添加账号',editUser:'更新账号',createUpload:'创建上传任务',extendUpload:'延长断点',
  retryUpload:'重新申请空间',finishUpload:'校验上传',deleteUser:'删除账号',
  verifyObjects:'校验文件内容',consolidate:'整理已有重复内容'
};
const navText = Object.fromEntries(nav.map(([k,,title])=>[k,title]));
const uid = () => crypto.randomUUID?.()||Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
const files = new Map();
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
let account;
const partSize = 4*1024*1024;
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
async function request(url, body) {
  const options={headers:{'X-Drive':'1'},cache:'no-store'};
  if(body!==undefined) {
    if(account)options.headers['X-Drive-User']=String(account);
    options.method='POST';
    options.body=body instanceof Blob?body:JSON.stringify(body);
    if(!(body instanceof Blob))options.headers['Content-Type']='application/json';
  }
  let res, data;
  try {
    res=await fetch(url,options);
    data=await res.json();
  } catch {
    const e=new Error('连接中断，结果尚未确认。请检查本机服务并重试。');
    e.uncertain=true;throw e;
  }
  if(!res.ok)throw new Error(data.error||'操作未完成');
  return data;
}
// Only replay exactly the same intent when a response was lost.
async function send(v) {
  const body={key:uid(),...v};
  try{return await request('/api/action',body)}
  catch(e){ if(e.uncertain)return request('/api/action',body);throw e; }
}
const app=Vue.createApp({
  mixins:[window.DriveSearch,window.LibraryMixin,window.CollectionsMixin,window.PortableMixin,window.SpacesMixin,window.PhotoQueueMixin],
  data:()=>({
    nav, labels, mobile:[nav[0],nav[6],nav[7],['more','Menu','更多']],
    page:'files',folder:0,s:{},clock:Math.floor(Date.now()/1000),loaded:false,syncing:false,
    loginName:'',pass:'',quota:50,busy:false,query:'',sortBy:'modified',selection:[],mobileDetail:false,
    notice:'',detail:'',error:'',mode:'',modalError:'',target:null,form:{},category:0,
    publicToken:location.hash.match(/^#share\/([a-zA-Z0-9_-]+)$/)?.[1],
    running:{},paused:{},taskErrors:{},uploadTarget:null,resumeId:0,readSequence:0,
    queue:[],processing:false
  }),
  computed:{
    drive(){return this},
    user(){return this.s.user},
    prefs(){return this.user?.prefs||{}},
    grid(){return this.prefs.grid||false},
    map(){return Object.fromEntries((this.s.nodes||[]).map(f=>[f.id,f]))},
    balance(){return this.user.quota-this.user.used-this.user.reserved},
    free(){return Math.max(0,this.balance)},
    title(){return this.searching?'搜索结果':(this.page==='files'&&this.folder?this.map[this.folder]?.name:navText[this.page]||'更多')},
    browser(){return ['files','recent','favorites','trash'].includes(this.page)},
    folders(){return this.s.nodes.filter(f=>f.folder&&!f.trash)},
    parents(){return this.folder?[{id:0,name:'我的文件'},...this.ancestors(this.folder).slice(0,-1)]:[]},
    selected(){return this.selection.length===1?this.map[this.selection[0]]:null},
    settingsMatches(){
      const q=this.query.trim().toLowerCase();
      if(!q||this.filter||this.spaceScope!=='all'||this.lifeScope!=='active'||this.scopeId)return [];
      const sections={
        '个人设置':['记录最近使用','清空最近使用','文件视图','修改密码','重置偏好','播放进度','导出个人数据','上传限速','分享到期提醒','配额提醒','上传进度提示'],
        '空间':['自动清理规则','容量趋势','按目录分析'],
        '整理与查找':['常用位置','保存的视图','重复文件报告','相似图片'],
        '维护计划':['增量校验','定期巡检','计划备份','备份差异检查','恢复演练','升级检查','健康报告'],
        '系统设置':['上传完成后自动保存','保留历史版本','文档内容搜索','图片文字搜索','新写入去重','保留上传断点','新链接默认有效期','访问范围'],
        '账号与配额':['添加账号','停用账号','删除账号','重置密码'],
        '存储维护':['检查与清理','整理已有重复内容','校验文件内容','重建文字索引','清除文字索引','删除旧实例副本'],
        '备份与迁移':['创建备份','删除备份','恢复','迁移'],
        '后台索引':['索引资源设置','暂停全部索引','并行处理','分析内存预算','失败后自动重试'],'概览':['安全停机'],'照片索引':['人脸','场景与物体','语义搜索','地理位置','缩略图','照片分析模型']
      };
      return Object.entries(sections).filter(([s])=>['个人设置','空间','整理与查找'].includes(s)||this.user.admin)
        .flatMap(([s,entries])=>[s,...entries].filter(v=>v.includes(q)).map(v=>({section:s,title:v})));
    },
    emptyText(){return {files:'文件夹是空的',trash:'回收站是空的',favorites:'还没有收藏的文件',recent:this.prefs.recents?'还没有最近使用的文件':'记录最近使用已关闭，可在个人设置开启'}[this.page]},
    rows(){
      const search=this.searching;
      if(search&&(this.searchBusy||this.searchError))return [];
      if(this.page==='recent'&&!search)return this.prefs.recents?(this.prefs.recent||[]).map(i=>this.map[i]).filter(f=>f&&!f.trash):[];
      return this.s.nodes.filter(f=>{
        if(search)return !!this.matches[f.id];
        if(this.page==='trash')return f.trash===f.id&&(this.trashScope==='all'||f.space===this.trashScope);
        if(f.trash)return false;
        if(this.page==='favorites')return f.fav;
        return f.parent===this.folder;
      }).sort((a,b)=>Number(b.folder)-Number(a.folder)||this.compareRows(a,b))
    },
    pending(){return this.s.uploads.filter(t=>['uploading','importing','ready','waiting'].includes(t.status))},
    completed(){return this.s.uploads.filter(t=>['saved','cancelled','expired'].includes(t.status)).slice(0,60)},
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
    danger(){return ['trash','purge','purgeAll','cancelUpload','deleteVersion','revokeShare'].includes(this.mode)},
    linksAffected(){return this.linkCount(this.form.items)}
  },
  methods:{
    bytes:asBytes, kind:fileType,
    stamp(t){return new Date(t*1000).toLocaleString('sv-SE').slice(0,16)},
    width(n){return {width:Math.min(100,100*n/this.user.quota)+'%'}},
    url(id,preview=false){return '/api/download?version='+id+(preview?'&preview=1':'')},
    link(token){return location.origin+'/#share/'+token},
    feedback(text,detail=''){this.notice=text;this.detail=detail;this.error=''},
    fail(e){if(this.mode)this.modalError=e.message;else this.error=e.message},
    // A command awaiting its state must not continue against an old
    // snapshot just because a newer refresh started in another panel.
    refresh(){return this.latestRead=this.readSnapshot(++this.readSequence)},
    async readSnapshot(seq){
      try{
        const data=await request('/api/state');
        if(seq!==this.readSequence)return this.latestRead;
        if(account&&account!==data.user?.id){
          files.clear();this.queue=[];location.replace('/');location.reload();return
        }
        account=data.user?.id;
        this.s=data;this.loaded=true;this.error='';
        this.clock=Math.floor(Date.now()/1000);
        if(!data.user){this.close();return}
        if(this.searching)this.scheduleSearch();
        const active=new Set(this.pending.map(t=>t.id));
        for(const id of files.keys())if(!active.has(id)&&!this.running[id])files.delete(id);
        for(const id of Object.keys(this.taskErrors))if(!active.has(+id))delete this.taskErrors[id];
        if(this.folder&&(!this.map[this.folder]||this.map[this.folder].trash)){this.folder=0;this.selection=[];}
        this.selection=this.selection.filter(id=>this.map[id]&&(this.searching||(this.page==='trash'?!!this.map[id].trash:!this.map[id].trash)))
      } catch(e){if(seq!==this.readSequence)return this.latestRead;this.error=e.message;}
    },
    async login(){
      if(this.busy)return;this.busy=true;
      try{
        await send({action:this.s.setup?'setup':'login',name:this.loginName,password:this.pass,quota:Math.round(this.quota*1e9)});
        this.pass='';await this.refresh();this.go('files');this.feedback('已登录',this.user?.name)
      }catch(e){this.error=e.message}finally{this.busy=false}
    },
    async logout(){
      try{await send({action:'logout'});files.clear();location.replace('/');location.reload()}catch(e){this.fail(e)}
    },
    async run(payload){
      try{
        const result=await send(payload);
        await this.refresh();
        if(this.error)throw new Error('操作已提交，状态刷新失败。请先刷新核对结果。');
        this.feedback((labels[payload.action]||'操作')+'已完成',payload.name||'');
        return result;
      }catch(e){this.fail(e);throw e;}
    },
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
      if(section==='个人设置')this.go('settings');
      else if(section==='空间')this.go('space');
      else if(section==='整理与查找')this.go('library');
      else {
        this.go('admin');
        this.$nextTick(()=>this.$refs.admin?.go(section,['恢复','迁移'].includes(title)?title:undefined))
      }
    },
    selectAll(e){this.selection=e.target.checked?this.rows.map(f=>f.id):[]},
    select(f){this.selection=[f.id];if(innerWidth<=760)this.enter(f)},
    unselect(){this.selection=[];this.mobileDetail=false},
    more(f){this.selection=[f.id];this.open('more',f)},
    ancestors(id){
      const items=[],seen=new Set();
      while(id&&this.map[id]&&!seen.has(id)){items.unshift(this.map[id]);seen.add(id);id=this.map[id].parent}
      return items;
    },
    pathOf(id){if(id===-1)return '照片空间';return ['我的文件',...this.ancestors(id).map(f=>f.name)].join(' / ')},
    subtree(f){
      if(!f.folder)return [f];
      return this.s.nodes.filter(n=>n.trash===f.trash&&(n.id===f.id||this.ancestors(n.parent).some(p=>p.id===f.id)))
    },
    totalSize(f){return this.subtree(f).reduce((sum,n)=>sum+n.size+n.history,0)},
    locate(f,versions=false){
      if(f.photo&&!f.trash){this.go('photos');this.photoFocus=f.id;return}
      if(f.trash)this.goTrash(f.space);
      else this.go('files',f.parent);
      this.selection=[f.id];this.mobileDetail=false;
      if(versions)this.showVersions(f);
      else this.$nextTick(()=>{const row=document.querySelector('[data-node="'+f.id+'"]');row?.focus();row?.scrollIntoView({block:'center'})});
    },
    enter(f){
      if(f.trash){this.mobileDetail=true;return}
      if(f.folder)this.go('files',f.id);
      else if(f.photo){
        const hit=this.previewHit(f);
        if(this.searching)this.showLocation(f);
        else this.locate(f);
        this.$nextTick(()=>this.$refs.photos?.beginView(f,false,hit))
      }else this.portablePreview(f);
      if(this.prefs.recents)this.savePrefs({recent:[f.id,...(this.prefs.recent||[]).filter(i=>i!==f.id)].slice(0,100)})
    },
    download(f){if(f.live){this.selection=[f.id];this.bundle();return}location.href=this.url(f.current);this.feedback('已请求下载',f.name)},
    bundle(){
      const form=document.createElement('form'),input=document.createElement('input');
      form.method='post';form.action='/api/export';form.target='_blank';
      input.type='hidden';input.name='items';
      input.value=JSON.stringify(this.selection.map(id=>({id,rev:this.map[id].rev})));
      form.append(input);document.body.append(form);form.submit();form.remove();
      this.feedback('已请求打包下载',this.selection.length+' 项')
    },
    async savePrefs(changes){
      try{await this.run({action:'prefs',prefs:{...this.prefs,...changes},previous:this.prefs});return true}catch{await this.refreshAfterError();return false}
    },
    async refreshAfterError(){const msg=this.error;await this.refresh();if(msg)this.error=msg},
    setView(grid){this.savePrefs({grid})},
    async favorite(f){
      try{await this.run({action:'favorite',id:f.id,rev:f.rev,value:!f.fav});this.feedback(f.fav?'已取消收藏':'已收藏',f.name)}catch{}
    },
    async copyLink(token){
      try{await navigator.clipboard.writeText(this.link(token));this.feedback('已复制链接');this.close()}
      catch{this.open('link');this.form.token=token;this.modalError='无法自动复制，请选中链接手动复制'}
    },
    async pauseShare(r){try{await this.run({action:'pauseShare',id:r.id,rev:r.rev,value:!r.paused})}catch{}},
    async defer(){
      if(this.busy)return;
      const d=this.form;
      this.busy=true;
      try{
        if(d.items.length>1){
          await this.run({action:'jobDefer',op:this.mode,parent:d.parent,key:'defer-'+d.key,
            items:d.items.map(n=>({id:n.id,rev:n.rev,name:n.name}))});
        }else{
          const n=d.items[0];
          await this.run({action:'defer',op:this.mode,id:n.id,rev:n.rev,parent:d.parent,
            name:d.name,plan:d.plan,key:'defer-'+d.key+'-'+n.id})
        }
        this.close();this.feedback('已留在任务与记录','原文件未改变')
      }catch(e){this.fail(e)}finally{this.busy=false}
    },
    resumePlan(p){
      const f=this.map[p.node];
      if(!f){this.error='原项目已移除，请刷新';return}
      this.selection=[f.id];this.open(p.action,f);
      Object.assign(this.form,{parent:p.parent,name:p.name,plan:p.id});
      if(f.rev!==p.rev)this.modalError='原项目已变化，请核对当前项目“'+f.name+'”及目标位置后再决定。'
    },
    async discardPlan(p){try{await this.run({action:'discardPlan',id:p.id})}catch{}},
    undo(r){
      const f=this.map[r.undo.id];
      if(!f||f.rev!==r.undo.rev||f.trash){this.error='文件状态已变化，请刷新并核对';return}
      this.selection=[f.id];this.open(r.action,f);
      Object.assign(this.form,{parent:r.undo.oldParent,name:r.undo.oldName,undo:true});
    },

    open(mode,item,version){
      const f=item||this.selected;
      this.mode=mode;this.modalError='';this.target=f;
      const items=mode==='purgeAll'?this.rows.slice():mode==='saveUpload'?[]:this.selection.map(id=>this.map[id]).filter(Boolean);
      if(this.searching&&['trash','move','copy'].includes(mode)){
        const chosen=new Set(items.map(i=>i.id));
        for(let i=items.length-1;i>=0;i--)if(this.ancestors(items[i].parent).some(p=>chosen.has(p.id)))items.splice(i,1);
      }
      let name=mode==='mkdir'?'':f?.name||(items.length===1?items[0].name:'');
      let parent=mode==='mkdir'?this.folder:f?.parent||0;
      if(mode==='saveUpload' && this.conflict(f)){
        const p=name.lastIndexOf('.');
        const stem=p>0?name.slice(0,p):name,ext=p>0?name.slice(p):'';
        for(let i=2;this.taken(name,parent);i++)name=stem+' ('+i+')'+ext;
      }
      const same=mode==='saveUpload'&&f.parent!==-1?this.s.nodes.find(n=>!n.trash&&!n.folder&&n.parent===f.parent&&n.name===f.name):null;
      this.form={items,name,parent,restoreOriginal:mode==='restore'&&items.length>1,version,same,asNew:!f?.target,tags:f?.tags||'',description:f?.description||'',days:this.s.settings.shareDays,code:'',key:uid()};
      if(mode==='purge'||mode==='purgeAll'){
        const form=this.form;
        send({action:'purgePreview',ids:items.map(i=>i.id)}).then(result=>{form.estimate=result}).catch(e=>{
          if(this.form===form)this.modalError=e.message
        })
      }
      this.$nextTick(()=>{if(this.mode)openDriveDialog(this.$refs.modal)})
    },
    close(){
      this.$refs.modal?.close();this.mode='';this.modalError='';this.form={};
    },
    async submit(){
      if(this.busy||this.syncing)return;
      this.busy=true;this.modalError='';
      const a=this.mode,f=this.target,d=this.form;
      try{
        if(a==='password'){
          await this.run({action:a,password:d.password,current:d.current});
        }else if(a==='resetPrefs'){
          await this.run({action:'prefs',prefs:{},previous:this.prefs})
        }else if(a==='clearRecords'){
          await this.run({action:a})
        }else if(a==='saveUpload'){
          await this.saveReady(f,{name:d.name,parent:d.parent,confirm:true,
            parentRev:this.map[d.asNew?d.parent:f.parent]?.rev||0,target:d.asNew?0:(f.target||d.same?.id),target_rev:d.asNew?0:(f.target_rev||d.same?.rev),discardHistory:!!d.discardHistory});
        }else if(a==='cancelUpload'){
          await this.run({action:a,id:f.id,rev:f.rev});files.delete(f.id);
        }else if(a==='mkdir'){
          await this.run({action:a,name:d.name,parent:this.folder,key:d.key})
        }else if(a==='mkdirTree'){
          const sub=f=>f.webkitRelativePath.split('/').slice(1,-1).join('/');
          const paths=[...new Set(d.batch.map(sub))];
          const result=await this.run({action:a,name:d.name,parent:d.parent,paths,key:d.key});
          this.go('files',result.id);
          this.enqueue(d.batch,null,file=>result.folders[sub(file)]);
        }else if(a==='share'){
          const result=await this.run({action:a,id:f.id,rev:f.rev,days:d.days,code:d.code,key:d.key});
          this.mode='link';this.form.token=result.token;return
        }else if(a==='revokeShare'||a==='deleteVersion'||a==='restoreVersion'||a==='tags'||a==='description'){
          await this.run({action:a,id:f.id,rev:f.rev,tags:d.tags,description:d.description,version:d.version});
        }else if(d.pendingJob||d.items.length>1||a==='purgeAll'){
          await window.submitFileBatch(this,a==='purgeAll'?'purge':a,d);
          if(this.form!==d)return;
        }else{
          const n=d.items[0];
          const payload={action:a,id:n.id,rev:n.rev,key:d.key+'-'+n.id,plan:d.plan};
          if(['rename','move','copy','restore'].includes(a))payload.name=d.name;
          if(['move','copy','restore'].includes(a)){
            payload.parent=n.photo?n.parent:d.parent;payload.parentRev=this.map[payload.parent]?.rev||0;
          }
          const result=await this.run(payload);
          this.unselect();
          if(result.lostAlbums)this.feedback('已恢复，部分相册已删除',result.lostAlbums+' 个相册关联无法恢复')
        }
        this.close()
      }catch(e){this.modalError=e.message}
      finally{this.busy=false}
    },
    taken(name,parent){return this.s.nodes.some(n=>n.name===name&&n.parent===parent&&!n.trash)},
    conflict(t){
      if(t.status!=='ready'||t.parent===-1)return '';
      if(t.parent&&(!this.map[t.parent]||this.map[t.parent].trash))return '原位置已不存在，请更换保存位置。';
      if(t.target && (this.map[t.target]?.rev!==t.target_rev||this.map[t.target]?.trash))return '原文件已经变化，可以另存为新文件。';
      if(!t.target&&this.taken(t.name,t.parent))return '目标目录已有同名文件，请重命名或更换位置。';
      return '';
    },
    status(t){
      if(t.status==='uploading'&&t.received===t.size)return t.error?'校验待重试':'等待校验';
      if(t.status==='uploading'&&!this.running[t.id])return '已暂停';
      return {waiting:'等待空间',uploading:'上传中',ready:'已校验，尚未保存',importing:'正在校验',saved:'已保存',cancelled:'已放弃',expired:'断点已过期'}[t.status]
    },
    pick(target=null){
      this.uploadTarget=target;
      const input=this.$refs.picker;input.multiple=!target;input.value='';input.click()
    },
    picked(e){
      const batch=[...e.target.files];e.target.value='';
      if(batch.length>1)this.$refs.intake.review(batch,'files');else this.enqueue(batch,this.uploadTarget)
    },
    folderPicked(e){
      const batch=[...e.target.files];e.target.value='';
      if(!batch.length)return;
      this.open('mkdirTree');
      Object.assign(this.form,{batch,parent:this.folder,name:batch[0].webkitRelativePath.split('/')[0]})
    },
    dropFiles(e){
      if(this.searching){this.error='搜索结果不能接收文件，请打开目标文件夹后上传';return}
      if(this.mode||document.querySelector('dialog[open]'))return;
      if(this.page==='photos')this.addPhotos([...e.dataTransfer.files]);
      else if(this.page==='files')this.$refs.intake.drop(e.dataTransfer)
    },
    clearQueue(){
      const count=this.queue.length;
      this.queue=[];this.queuePaused=false;this.feedback('已取消 '+count+' 项排队','已创建的上传任务不受影响')
    },
    async enqueue(items,target,directory,auto=this.s.settings.autoSave){
      const parent=this.folder;
      for(const file of items)this.queue.push({file,target:typeof target==='function'?target(file):target,parent:directory?directory(file):parent,auto,key:uid()});
      return this.processQueue()
    },
    async processQueue(){
      if(this.processing||this.queuePaused)return;
      this.processing=true;
      try{
        while(this.queue.length&&!this.queuePaused){
          const job=this.queue.shift(),{file,target,parent,auto,key}=job;
          try{
            const t=await this.run({action:'createUpload',key,name:file.name,size:file.size,parent,autoSave:auto,target:target?.id||0,target_rev:target?.rev||0});
            files.set(t.id,file);
            if(t.status==='waiting'){this.error='可用配额不足，请到上传空间处理';continue}
            await this.transferUpload(t.id,auto)
          }catch(e){this.queue.unshift(job);this.queuePaused=true;job.issue=e.message;this.fail(e)}
        }
      }finally{this.processing=false}
    },
    async extend(t){try{await this.run({action:'extendUpload',id:t.id,rev:t.rev})}catch{}},
    async retryUpload(t){
      try{
        const result=await this.run({action:'retryUpload',id:t.id,rev:t.rev});
        if(result.status==='uploading')this.resumeTask(this.s.uploads.find(x=>x.id===t.id));
      }catch{}
    },
    resumeTask(t){
      if(t.received===t.size||files.has(t.id)){this.transferUpload(t.id,t.autoSave);return}
      this.resumeId=t.id;this.$refs.resume.value='';this.$refs.resume.click()
    },
    async resumePicked(e){
      const file=e.target.files[0],t=this.s.uploads.find(n=>n.id===this.resumeId);
      e.target.value='';
      if(!t||!file)return;
      if(file.size!==t.size){this.error='文件大小与原文件不同，请重新选择';return}
      await this.transferUpload(t.id,t.autoSave,file)
    },
    async transferUpload(id,auto,reselected=null){
      if(this.running[id])return;
      this.running[id]=true;this.paused[id]=false;delete this.taskErrors[id];
      const t=this.s.uploads.find(x=>x.id===id),file=reselected||files.get(id);
      try{
        if(!t)throw Error('上传任务已变化，请刷新并核对结果');
        // Verify the complete prefix locally, without sending old bytes again.
        if(reselected&&t.received){
          let verified=0;
          for(const [start,size,hash] of await send({action:'partList',id})){
            if(this.paused[id])return;
            const sum=await driveHash(file.slice(start,start+size));
            if(start!==verified||sum!==hash)
              throw new Error('已上传部分与所选文件不一致，请重新选择原文件');
            verified+=size;
          }
          if(verified!==t.received)throw new Error('任务已变化，请重新核对进度');
        }
        // Only retain the replacement after every accepted byte has matched.
        if(reselected)files.set(id,reselected);
        // Explicitly hand an older API-created upload to the server before
        // sending the last part, keeping the original save policy intact.
        if(!t.delegated&&t.status==='uploading'){
          await send({action:'jobResumeUpload',id,rev:t.rev,autoSave:t.autoSave});
        }
        let offset=t.received;
        while(offset<t.size){
          if(this.paused[id]){this.feedback('已暂停上传',t.name);return}
          const size=Math.min(partSize,this.prefs.uploadLimit?Math.max(16384,this.prefs.uploadLimit*512):partSize);
          const part=file.slice(offset,Math.min(offset+size,t.size));
          await this.pace(part.size,id);
          if(this.paused[id]){this.feedback('已暂停上传',t.name);return}
          const result=await request('/api/part?id='+id+'&offset='+offset,part);
          offset+=part.size;
          const row=this.s.uploads.find(x=>x.id===id);
          if(row)row.received=result.received;
          if(this.prefs.progress!==false)this.feedback('上传中 '+Math.floor(offset/t.size*100)+'%',t.name)
        }
        this.feedback('正在校验',t.name);
        const result=await this.run({action:'finishUpload',id});
        files.delete(id);
        if(result.status==='saved'){this.feedback('已保存',this.map[result.node]?.name||t.name);return}
        if(result.error)throw Error(result.error);
        // Once the final byte reaches the server, the persisted save policy
        // belongs to the task. Never make a second browser-side attempt.
        this.feedback(auto?'已校验，请在上传空间确认保存':'已上传，等待保存',t.name)
      }catch(e){
        await this.refresh();
        const current=this.s.uploads.find(x=>x.id===id);
        if(!this.error&&current?.status==='saved'){
          files.delete(id);delete this.taskErrors[id];
          this.feedback('已保存',this.map[current.node]?.name||current.name);
          return
        }
        this.taskErrors[id]=current?.error||e.message;
        this.error=e.message+' · 进入任务与记录处理'
      }finally{delete this.running[id];delete this.paused[id]}
    },
    async saveReady(t,options){
      const result=await this.run({action:'saveUpload',id:t.id,rev:t.rev,...options});
      delete this.taskErrors[t.id];
      this.feedback('已保存',this.map[result.node]?.name||t.name)
    }
  },
  async mounted(){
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
