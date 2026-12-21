(() => {
  'use strict';
  const MiB = 1024 * 1024;
  const pathLimit = 65535;
  const formatError = '请使用本云盘生成的导出 ZIP 或完整分卷。文件损坏、缺卷或重新压缩后无法导入。';
  const guard = condition => { if (!condition) throw new Error(formatError) };
  const utf8 = new TextDecoder('utf-8', {fatal:true});
  const validName = s => typeof s === 'string' && s && s.trim() === s && s !== '.' && s !== '..'
    && !/[/\\\x00-\x1f\x7f-\x9f]/.test(s) && new TextEncoder().encode(s).length <= 255;
  const ext = name => name.split('.').at(-1).toLowerCase();

  // Read local headers only for our uncompressed ZIP format. A file in the
  // package never becomes a server path. Slices are fed into normal uploads.
  async function inspect(files, stop) {
    const list = [...files].sort((a,b)=>a.name.localeCompare(b.name));
    if (list.length>1 || /\.zip\.\d+$/i.test(list[0].name)) {
      const stem = list[0].name.replace(/\.00001$/, '');
      for (const [i, file] of list.entries()) {
        guard(file.name === stem+'.'+String(i+1).padStart(5,'0'));
        if (i < list.length-1) guard(file.size===list[0].size);
      }
    }
    const zip = list.length===1 ? list[0] : new Blob(list);
    guard(zip.size>=22 && Number.isSafeInteger(zip.size));
    const end = new DataView(await zip.slice(-22).arrayBuffer());
    guard(end.getUint32(0,true)===0x06054b50 && end.getUint16(20,true)===0);
    let pos = 0, buffer, base = -1;
    async function take(n) {
      guard(n>=0 && pos+n <= zip.size-22);
      if (!buffer || pos+n > base+buffer.byteLength) {
        base=pos;
        buffer=await zip.slice(base,base+Math.max(n,65536)).arrayBuffer();
      }
      const bytes=new DataView(buffer,pos-base,n);
      pos+=n;
      return bytes;
    }
    async function entry(path) {
      if (stop()) throw new Error('已取消读取');
      const head=await take(30);
      guard(head.getUint32(0,true)===0x04034b50 && !(head.getUint16(6,true)&9)
        && head.getUint16(8,true)===0);
      const name=await take(head.getUint16(26,true));
      guard(utf8.decode(name)===path);
      const extra=await take(head.getUint16(28,true));
      let size=head.getUint32(22,true);
      if (size===0xffffffff) {
        let found=false;
        for(let i=0; i+4<=extra.byteLength; ) {
          const length=extra.getUint16(i+2,true);
          if (extra.getUint16(i,true)===1 && length>=8 && i+4+length<=extra.byteLength) {
            size=Number(extra.getBigUint64(i+4,true));found=true;break;
          }
          i+=length+4;
        }
        guard(found);
      }
      guard(Number.isSafeInteger(size) && pos+size <= zip.size-22);
      const data=zip.slice(pos,pos+size);
      pos+=size;
      return data;
    }
    const meta=await entry('manifest.json');
    const sum=await entry('manifest.sha256');
    guard(meta.size<=32*MiB && sum.size<=128);
    const digest=await window.driveHash(meta,stop);
    guard((await sum.text()).trim()===digest+'  manifest.json');
    const manifest=JSON.parse(await meta.text());
    guard(manifest.format==='cloud-drive-export-1' && Array.isArray(manifest.entries)
      && manifest.entries.length<=100000);
    const seen=new Set(), result=[];
    for(const rec of manifest.entries) {
      const path=rec.path;
      guard(typeof path==='string' && path.length<=pathLimit && !seen.has(path));
      seen.add(path);
      const folder=path.endsWith('/');
      const parts=(folder ? path.slice(0,-1) : path).split('/');
      guard(parts.length>=2 && ['files','pending','trash','history'].includes(parts[0])
        && parts.every(validName));
      const name=parts.pop();
      const data=await entry(path);
      guard(folder ? data.size===0 : data.size===rec.size && /^[0-9a-f]{64}$/.test(rec.sha256));
      result.push({path,name,folder,dir:parts.join('/'),data,hash:rec.sha256,
        selected:parts[0]==='files',version:rec.version});
    }
    guard((await take(4)).getUint32(0,true)===0x02014b50);
    guard(end.getUint16(10,true)===Math.min(result.length+2,65535));
    guard(end.getUint32(16,true)===Math.min(pos-4,0xffffffff));
    return {result,digest};
  }

  window.PortableMixin = {
    methods:{
      portablePreview(f) { this.close(); this.$refs.portable.open('preview',f) },
      portableExport(personal=false) { this.close(); this.$refs.portable.open('export',!!personal) },
      portableImport() {
        if(this.page!=='files'||this.searching){this.fail(new Error('请先打开要导入的文件夹'));return}
        this.close(); this.$refs.portable.open('import')
      }
    }
  };

  // Only the positive content predicates that actually matched this version
  // are eligible for navigation. Metadata-only terms do not mark the body.
  function textOffsets(text, terms) {
    if(!text||!terms?.length)return new Uint32Array();
    const alternatives=terms.slice().sort((a,b)=>b.value.length-a.value.length).map(({match,value})=>{
      const escaped=value.replace(/[.*+?^\x24{}()|[\]\\]/g,'\\$&');
      return (['prefix','exact'].includes(match)?'^':'')+escaped+(['suffix','exact'].includes(match)?'$':'')
    });
    const pattern=new RegExp(alternatives.join('|'),'giu');
    let offsets=new Uint32Array(128),length=0;
    for(const found of text.matchAll(pattern)){
      if(length===offsets.length){
        const next=new Uint32Array(length*2);
        next.set(offsets);offsets=next
      }
      offsets[length++]=found.index;
      offsets[length++]=found.index+found[0].length
    }
    return offsets.subarray(0,length)
  }

  // Keep the complete text selectable without creating millions of DOM nodes
  // for e.g. a one-character search in a large log. Every result is reachable.
  const MatchedText={
    props:{text:String,offsets:Uint32Array,index:Number,hidden:Boolean},
    render(){
      const {text,offsets,index,hidden}=this;
      if(!text)return '没有可显示的正文';
      if(hidden||!offsets.length)return text;
      const start=Math.max(0,index-256),end=Math.min(offsets.length/2,index+257);
      const body=[];
      let at=0;
      for(let i=start;i<end;i++){
        const from=offsets[2*i],to=offsets[2*i+1];
        body.push(text.slice(at,from),Vue.h('mark',{key:i,class:{'text-current':index===i}},text.slice(from,to)));
        at=to
      }
      body.push(text.slice(at));
      return body
    }
  };

  const initial = () => ({
    mode:'',file:null,kind:'',text:'',error:'',note:'',busy:false,filter:'',
    hit:null,playedHit:false,matchIndex:0,matchHidden:false,page:1,pages:0,pageStarts:[],locationError:'',
    subtitle:'',subtitleName:'',entries:[],entryCount:0,previewIssue:null,recording:null,
    requestedParts:new Set(),originalRequested:false,
    personal:false,extras:false,versions:'current',split:0,items:[],archive:null,
    records:[],digest:'',target:0,tree:false,folderName:'导入的文件',mkKey:'',
    committing:false, inspectPage:0, expires:false
  });

  window.PortablePanel = {
    components:{SearchImage:window.SearchImage,MatchControls:window.MatchControls,MatchedText},
    props:{drive:{type:Object,required:true}},
    data:()=>({...initial(),generation:0,timer:null}),
    computed:{
      title(){return this.mode==='preview'?'预览':this.mode==='export'?(this.personal?'导出个人数据':'导出文件'):'导入导出包'},
      src(){return this.file?this.drive.url(this.file.current,true):''},
      activeHit(){return window.validPreviewHit(this.drive,this.file,this.hit)},
      offsets(){return textOffsets(this.text,this.activeHit?.terms)},
      hitPage(){
        const position=this.offsets[2*this.matchIndex];
        let lo=0,hi=this.pageStarts.length;
        while(lo<hi){
          const mid=(lo+hi)>>1;
          if(this.pageStarts[mid]<=position)lo=mid+1;
          else hi=mid
        }
        return lo
      },
      pdfExcerpt(){
        const start=this.offsets[2*this.matchIndex],end=this.offsets[2*this.matchIndex+1];
        return [this.text.slice(Math.max(this.pageStarts[this.hitPage-1],start-48),start),
          this.text.slice(start,end),this.text.slice(end,Math.min(this.pageStarts[this.hitPage]??this.text.length,end+64))]
      },
      filteredEntries(){return this.entries.filter(e=>e.path.toLowerCase().includes(this.filter.trim().toLowerCase()))},
      exportSize(){
        const {s,map}=this.drive;
        const selected=new Set(this.items.map(n=>n.id));
        let files=0,bytes=0;
        // A selected ancestor and its selected child export only one copy.
        // A Live Photo has two current originals and no history.
        const contains=n=>{
          if(this.personal)return !n.trash||this.extras;
          if(n.trash)return false;
          for(let p=n;p;p=map[p.parent])if(selected.has(p.id))return true;
          return false
        };
        for(const v of s.versions){
          const n=map[v.node];
          if(!n||!contains(n))continue;
          const current=v.id===n.current;
          if(current?this.versions==='history':this.versions==='current')continue;
          files++;bytes+=v.size;
          if(current&&n.live){files++;bytes+=n.live.size}
        }
        if(this.personal&&this.extras&&this.versions!=='history'){
          for(const t of s.uploads)if(t.status==='ready'){files++;bytes+=t.size}
        }
        return {files,bytes}
      },
      rows(){return this.records.filter(r=>!r.folder||this.tree)},
      picked(){return this.rows.filter(r=>r.selected)},
      filtered(){return this.rows.filter(r=>r.path.toLowerCase().includes(this.filter.trim().toLowerCase()))},
      visible(){return this.filtered.slice(this.inspectPage*80,this.inspectPage*80+80)},
      matchedIssues(){return this.filtered.filter(r=>this.conflicts.has(r.path))},
      total(){return this.picked.reduce((sum,r)=>sum+r.data.size,0)},
      targetPath(){return this.drive.pathOf(this.target)},
      folders(){
        const set=new Set(['']);
        if(this.tree) for(const r of this.picked){
          let path=r.folder?r.path.slice(0,-1):r.dir;
          while(path && !set.has(path)){
            set.add(path);path=path.split('/').slice(0,-1).join('/');
          }
        }
        return set;
      },
      conflicts(){
        const used = new Set(this.tree?this.folders:this.drive.s.nodes
          .filter(n=>!n.trash && n.parent===this.target).map(n=>n.name));
        const issues = new Map();
        for(const r of this.picked) {
          if(r.folder) continue;
          const path=(this.tree?r.dir+'/':'')+r.name;
          if(!validName(r.name))issues.set(r.path,'名称无效');
          else if(used.has(path))issues.set(r.path,'同名冲突');
          used.add(path);
        }
        return issues;
      },
      problem(){
        if(this.target && (!this.drive.map[this.target]?.folder||this.drive.map[this.target]?.trash))return '原目标文件夹已不可用，请重新选择。';
        if(this.tree&&!validName(this.folderName))return '请填写有效的新文件夹名称。';
        if(this.tree&&this.drive.taken(this.folderName,this.target))return '目标位置已有同名项目，请更换新文件夹名称。';
        if(this.conflicts.size)return this.conflicts.size+' 个名称需要处理。可改名、取消勾选，或更换目标文件夹。';
        return '';
      }
    },
    methods:{
      open(mode, arg) {
        const gen=++this.generation;
        Object.assign(this,initial(),{mode});
        if(mode==='preview') {
          this.file=arg;
          this.hit=this.drive.previewHit(arg);
          this.loadPreview(gen);
        } else if(mode==='export') {
          this.personal=arg; this.versions=arg?'all':'current';
          this.mkKey=uid();
          this.items=arg?[]:this.drive.pickedRows.map(({id,rev})=>({id,rev}));
        } else {
          this.target=this.drive.folder;
        }
        this.$nextTick(()=>{if(gen===this.generation)openDriveDialog(this.$refs.dialog)});
      },
      close(){
        if(this.committing)return;
        if(this.mode==='preview')this.savePosition();
        ++this.generation;
        clearTimeout(this.timer);this.timer=null;
        this.clearSubtitle();
        if(this.archive)this.release(this.archive.ticket);
        this.$refs.dialog?.close();
        Object.assign(this,initial());
      },
      release(ticket){
        return request('/api/portable/release',{ticket}).catch(()=>{
          this.drive.fail(new Error('暂存包未能立即释放，15 分钟内将自动清理'))
        })
      },
      pageLeaving(){
        if(!this.archive||this.expires)return;
        this.expires=true;
        fetch('/api/portable/release',{method:'POST',keepalive:true,
          headers:{'X-Drive':'1','Content-Type':'application/json','X-Drive-User':String(this.drive.user.id)},
          body:JSON.stringify({ticket:this.archive.ticket})}).catch(()=>{});
      },
      async loadPreview(gen){
        this.previewIssue=null;
        const type=this.drive.kind(this.file);
        if(type==='image'){this.kind=type;return}
        this.busy=true;
        // Native players report readiness themselves.
        if(type==='audio'||type==='video'){this.kind=type;return}
        if(type==='pdf')this.kind='pdf';
        try{
          const data=await request('/api/portable/preview',{version:this.file.current,locate:!!this.activeHit});
          if(gen!==this.generation)return;
          this.kind=data.kind;this.text=data.text||'';this.pages=data.pages||0;
          this.pageStarts=data.pageStarts||[];this.locationError=data.locationError||'';
          this.entries=data.entries||[];this.entryCount=data.total||0;
          if(this.offsets.length)this.locateText()
        }catch(e){
          if(gen===this.generation)this.previewIssue={
            message:e.unconfirmed?'读取预览时连接中断，请重试。':e.message,retry:!!e.unconfirmed
          }
        }
        finally{if(gen===this.generation)this.busy=false}
      },
      retryPreview(){
        if(this.busy||!this.previewIssue?.retry)return;
        if(!this.$refs.media)return this.loadPreview(this.generation);
        this.busy=true;this.previewIssue=null;
        this.$refs.media.load()
      },
      locateText(step=0){
        const total=this.offsets.length/2;
        if(!total)return;
        this.matchHidden=false;
        this.matchIndex=(this.matchIndex+step+total)%total;
        if(this.kind==='pdf')this.setPage(this.hitPage);
        else this.$nextTick(()=>{
          const text=this.$refs.text,hit=text?.querySelector('.text-current');
          if(!hit)return;
          const box=hit.getBoundingClientRect(),area=text.getBoundingClientRect();
          text.scrollTop+=box.top+box.height/2-area.top-text.clientHeight/2
        })
      },
      setPage(n){this.page=Math.max(1,Math.min(this.pages||1000000,Math.trunc(Number(n))||1))},
      manageMedia(faces){
        const file=this.file;
        this.close();
        this.drive.manageMedia(file,faces);
      },
      addToAlbum(){
        const file=this.file;
        this.close();
        this.drive.addToAlbum([file])
      },
      locateVideo(step=0){
        const el=this.$refs.media,times=this.activeHit?.times;
        if(!el||!times?.length||!el.readyState)return;
        this.matchIndex=(this.matchIndex+step+times.length)%times.length;
        const time=times[this.matchIndex];
        el.currentTime=Math.min(time,el.duration);
        this.note='已定位到 '+this.drive.mediaTime(time,true)+'。';
      },
      mediaReady(e){
        const el=e.target;
        if(el!==this.$refs.media)return;
        this.busy=false;
        if(this.activeHit?.times.length){this.locateVideo();return}
        const pos=this.drive.prefs.positions?.[this.file.current];
        if (this.drive.prefs.playback && Number.isFinite(pos) && pos>0 && pos<el.duration-2) {
          el.currentTime=pos;
          this.note='已从上次播放位置继续。';
        }
      },
      mediaError(e){
        if(e.target!==this.$refs.media)return;
        this.busy=false;
        this.previewIssue={message:'无法播放此文件，请重试或下载原件查看。',retry:true};
      },
      savePosition(){
        const el=this.$refs.media;
        if(!el||this.recording!==null||!this.drive.prefs.playback||!el.readyState||!Number.isFinite(el.duration))return;
        // Merely inspecting a search result should not erase the resume point.
        if(this.hit?.times.length&&!this.playedHit)return;
        const version=this.file.current;
        const position=el.currentTime>=1&&el.currentTime<el.duration-2?Math.floor(el.currentTime):0;
        this.drive.savePrefs({positions:(previous={})=>{
          const live=new Set(this.drive.s.versions.map(v=>String(v.id)));
          const kept=Object.entries(previous).filter(([k])=>live.has(k)&&k!==String(version));
          const next=Object.fromEntries(kept.slice(position?-49:-50));
          if(position&&live.has(String(version)))next[version]=position;
          return next
        }},true);
      },
      async togglePlayback(value){
        if(this.recording!==null)return;
        const gen=this.generation;
        this.note='';this.error='';this.recording=value;
        const saved=await this.drive.savePrefs({playback:!!value});
        if(gen!==this.generation)return;
        this.recording=null;
        if(saved)this.note=value?'已开启记录播放进度。':'记录播放进度已关闭，已有进度可在个人设置清空。';
        else this.error=this.drive.readError||this.drive.error||'未能保存播放设置，请重试。';
      },
      clearSubtitle(){
        if(this.subtitle)URL.revokeObjectURL(this.subtitle);
        this.subtitle='';this.subtitleName='';
      },
      async pickedSubtitle(e){
        const f=e.target.files[0];e.target.value='';
        if(!f)return;
        const gen=this.generation;
        this.error='';
        try{
          if(f.size>2*MiB||!['vtt','srt'].includes(ext(f.name)))throw new Error('请选择 2 MiB 以内的 UTF-8 编码 VTT 或 SRT 字幕。');
          let text=(await f.text()).trim().replace(/\r\n?/g,'\n');
          if(gen!==this.generation)return;
          if(ext(f.name)==='srt')text='WEBVTT\n\n'+text.replace(/(\d\d:\d\d:\d\d),(\d{3})/g,'$1.$2');
          if(!/^WEBVTT\b/.test(text)||!text.includes('-->'))throw new Error('字幕缺少有效时间轴。');
          this.clearSubtitle();
          this.subtitle=URL.createObjectURL(new Blob([text],{type:'text/vtt'}));this.subtitleName=f.name;
        }catch(e){if(gen===this.generation)this.error=e.message}
      },
      editExport(){
        clearTimeout(this.timer);
        if(!this.expires)this.release(this.archive.ticket);
        this.expires=false;this.archive=null;this.error='';this.requestedParts.clear();this.mkKey=uid()
      },
      async build(){
        if(this.busy||(this.archive&&!this.expires))return;
        if(this.expires)this.editExport();
        const gen=this.generation;
        this.busy=true;this.error='';
        try{
          const archive=await request('/api/portable/export',{key:this.mkKey,personal:this.personal,items:this.items,versions:this.versions,
            extras:this.extras&&this.personal,split:this.split*MiB});
          if(gen!==this.generation){this.release(archive.ticket);return}
          this.archive=archive;
          this.timer=setTimeout(()=>{if(this.generation===gen)this.expires=true},Math.max(0,archive.expires*1000-Date.now()));
        }catch(e){if(this.generation===gen)this.error=e.message}
        finally{if(this.generation===gen)this.busy=false}
      },
      partLink(i){return '/api/portable/download?ticket='+this.archive.ticket+'&part='+i},
      partSize(i){return this.drive.bytes(Math.min(this.archive.split,this.archive.bytes-this.archive.split*(i-1)))},
      async readPackage(e){
        const list=[...e.target.files];e.target.value='';
        if(!list.length)return;
        const gen=this.generation;
        this.error='';this.busy=true;
        this.records=[];this.digest='';this.filter='';this.inspectPage=0;
        this.note='正在本地读取清单…';
        try{
          const result=await inspect(list,()=>gen!==this.generation);
          if(gen!==this.generation)return;
          this.records=result.result;this.digest=result.digest;
          this.tree=false;
          this.note='清单校验通过。导入前将逐项核对 SHA-256。';
        }catch(e){
          if(gen===this.generation){this.note='';this.error=formatError}
        }finally{if(gen===this.generation)this.busy=false}
      },
      mark(value){for(const r of this.filtered)r.selected=value},
      resetImport(){
        for(const r of this.records){
          r.selected=r.path.startsWith('files/');
          if(!r.folder)r.name=r.path.split('/').pop()
        }
        this.inspectPage=0;this.filter='';this.error='';this.note='已恢复清单中的名称和初始勾选，导入位置保持不变。'
      },
      fixConflicts(skip){
        const used=new Set(this.tree ? this.folders:this.drive.s.nodes.filter(n=>!n.trash&&n.parent===this.target).map(n=>n.name));
        // Reserve names of unfiltered and valid rows before numbering, so
        // resolving “a” cannot unexpectedly rename a separate “a (2)”.
        for(const r of this.picked)if(!r.folder)used.add((this.tree?r.dir+'/':'')+r.name);
        const issues=this.conflicts;
        let changed=0;
        for(const r of this.matchedIssues) {
          const dir=this.tree?r.dir+'/':'';
          if(skip){r.selected=false;changed++;continue}
          if(issues.get(r.path)!=='同名冲突')continue;
          let name=r.name;
          const dot=name.lastIndexOf('.');
          const base=dot>0?name.slice(0,dot):name, suffix=dot>0?name.slice(dot):'';
          for(let i=2;used.has(dir+name);i++)name=base+' ('+i+')'+suffix;
          used.add(dir+name);r.name=name;changed++
        }
        this.note=(skip?'已跳过 ':'已编号 ')+changed+' 项。确认导入前可重置名称和勾选。'
      },
      async importFiles(){
        if(!this.picked.length||this.problem||this.busy)return;
        const gen=this.generation,stop=()=>gen!==this.generation;
        this.busy=true;this.error='';
        const picked=this.picked.filter(r=>!r.folder);
        const batch=[];
        const parent=this.target;
        const expected=this.drive.map[parent]?.rev||0;
        const expectedPath=this.targetPath;
        try{
          for(const [i,r] of picked.entries()){
            this.note='正在校验 '+(i+1)+' / '+picked.length+' · '+r.path;
            const digest=await window.driveHash(r.data,stop);
            if(stop())return;
            if(digest!==r.hash)throw new Error(r.path+' 未通过 SHA-256 校验，本次未导入任何文件。');
            const file=new File([r.data],r.name);
            batch.push({file,dir:r.dir});
          }
          const refreshed=await this.drive.refresh();
          if(stop())return;
          if(!refreshed)throw new Error(this.drive.readError||this.drive.error||'未能核对目标位置，请重试。');
          if(this.problem||expectedPath!==this.targetPath||expected!==(this.drive.map[parent]?.rev||0))
            throw new Error('目标位置已变化，请重新核对冲突后再试。');
          let location=parent, folders;
          if(this.tree){
            this.committing=true;
            this.note='正在创建目录…';
            const tree=await this.drive.run({action:'mkdirTree',parent,parentRev:expected,
              name:this.folderName,paths:[...this.folders].sort()},this.records);
            this.committing=false;
            if(stop())return;
            location=tree.id;folders=tree.folders;
          }
          this.close();
          this.drive.go('files',location);
          if(batch.length)this.drive.enqueue(batch.map(({file,dir})=>({file,parent:folders?folders[dir]:parent})));
          this.drive.feedback('已核对导入内容',batch.length?'已加入上传队列 '+batch.length+' 项':'已创建所选目录');
        }catch(e){
          if(!stop()){this.error=e.message;this.note=''}
        }finally{if(!stop()){this.committing=false;this.busy=false}}
      }
    },
    mounted(){window.addEventListener('pagehide',this.pageLeaving)},
    beforeUnmount(){window.removeEventListener('pagehide',this.pageLeaving);this.close()},
    template:`
<dialog ref="dialog" class="portable" :class="{'portable-preview':mode==='preview'}" @cancel.prevent="close" aria-labelledby="portable-title">
  <template v-if="mode">
    <header class="line-between">
      <div><h2 id="portable-title">{{title}}</h2><strong v-if="file">{{file.name}}</strong></div>
      <button type="button" class="icon-btn" :disabled="committing" aria-label="关闭预览或导出面板" @click="close"><ic n="X"></ic></button>
    </header>
    <section class="portable-content">
      <div v-if="mode==='preview'" class="portable-view">
        <div v-if="file.media||file.photo" class="actions">
          <button v-if="kind==='image'" @click="drive.openVisual(file)">用此图搜索</button>
          <button v-if="kind==='video'" :disabled="busy||!!previewIssue" @click="drive.openVisual($refs.media)">用当前画面搜索</button>
          <button @click="manageMedia(false)">媒体详情</button>
          <button v-if="file.photo&&!file.trash" @click="addToAlbum">添加到相册</button>
          <button @click="manageMedia(true)">标记与纠正人物</button>
        </div>
        <template v-if="activeHit&&!busy&&!previewIssue&&['pdf','text'].includes(kind)">
          <match-controls v-if="offsets.length" :count="offsets.length/2" :index="matchIndex"
            :hidden="matchHidden" :locate="hitPage?'定位至第 '+hitPage+' 页':'定位正文'"
            @step="locateText" @locate="locateText()" @toggle="matchHidden=!matchHidden"></match-controls>
          <small class="muted" v-else>{{locationError||'未能在预览中定位文字'}}。搜索摘要 · {{activeHit.snippet}}</small>
          <div class="pdf-match" v-if="hitPage&&!matchHidden">
            <strong>第 {{hitPage}} 页</strong> {{pdfExcerpt[0]}}<mark>{{pdfExcerpt[1]}}</mark>{{pdfExcerpt[2]}}
          </div>
        </template>
        <search-image v-if="kind==='image'" preview :key="file.current" :src="src" :alt="file.name" :hit="activeHit"></search-image>
        <template v-else-if="kind==='pdf'">
          <div class="actions">
            <button @click="setPage(page-1)" :disabled="page<=1">上一页</button>
            <label>第 <input aria-label="PDF 页码" type="number" min="1" :max="pages||undefined" :value="page" @change="setPage($event.target.value)"> 页</label>
            <span v-if="pages">共 {{pages}} 页</span>
            <button @click="setPage(page+1)" :disabled="pages>0&&page>=pages">下一页</button>
            <small>翻页依赖浏览器内置 PDF 阅读器。</small>
          </div>
          <p v-if="busy&&activeHit" role="status" class="portable-reading"><span class="wait-icon" aria-hidden="true"></span>正在定位 PDF 正文…</p>
          <iframe v-else :src="src+'#page='+page" :key="page" title="PDF 预览"></iframe>
        </template>
        <template v-else-if="kind==='video'||kind==='audio'">
          <div class="actions" v-if="activeHit?.times.length">
            <button v-if="activeHit.times.length>1" :disabled="busy||!!previewIssue" @click="locateVideo(-1)">上一处</button>
            <button :disabled="busy||!!previewIssue" @click="locateVideo()">定位至 {{drive.mediaTime(activeHit.times[matchIndex],true)}}</button>
            <span role="status">{{matchIndex+1}} / {{activeHit.times.length}}</span>
            <button v-if="activeHit.times.length>1" :disabled="busy||!!previewIssue" @click="locateVideo(1)">下一处</button>
          </div>
          <component :is="kind" ref="media" @play="playedHit=true" :src="src" controls preload="metadata" @loadedmetadata="mediaReady" @error="mediaError">
            <track v-if="subtitle" :key="subtitle" kind="subtitles" srclang="zh" label="本地字幕" :src="subtitle" default @load="$event.target.track.mode='showing'" @error.stop="error='无法解析字幕，请选择其他文件。'">
          </component>
          <p v-if="busy" role="status" class="actions"><span class="wait-icon" aria-hidden="true"></span>正在读取{{kind==='video'?'视频':'音频'}}…</p>
          <div class="actions">
            <label><input type="checkbox" :checked="recording??!!drive.prefs.playback" :disabled="recording!==null" @change="togglePlayback($event.target.checked)"> 记录播放进度</label>
            <span v-if="recording!==null" role="status"><span class="wait-icon" aria-hidden="true"></span>正在保存…</span>
            <button v-if="kind==='video'" @click="$refs.subtitleInput.click()">加载本地字幕</button>
            <input hidden type="file" ref="subtitleInput" accept=".srt,.vtt" @change="pickedSubtitle">
            <button class="link" v-if="subtitle" @click="clearSubtitle">移除字幕 · {{subtitleName}}</button>
          </div>
          <small class="muted">开启后，关闭预览时保存进度。可在个人设置清空。<template v-if="kind==='video'">支持 VTT 和 SRT 字幕，仅本次预览可用。</template></small>
        </template>
        <template v-else-if="kind==='zip'">
          <div class="actions"><b>ZIP 目录</b><span>显示 {{filteredEntries.length}} / {{entryCount}} 项</span>
            <input type="search" placeholder="筛选包内路径" v-model="filter"></div>
          <small class="muted">只读取目录，不解压文件。{{entries.length<entryCount?'目录较大，仅展示前 5000 项或 1 MiB 路径。':''}}</small>
          <div class="portable-list">
            <div class="portable-line" v-for="(e,i) in filteredEntries" :key="i">
              <span>{{e.path}}</span><small>{{e.folder?'文件夹':drive.bytes(e.size)}}</small>
            </div>
          </div>
        </template>
        <template v-else-if="kind==='text'">
          <small class="muted">正文预览 · 只读，文档排版、插图与样式请下载原件查看。</small>
          <pre class="portable-text" ref="text"><matched-text :text="text" :offsets="offsets" :index="matchIndex" :hidden="matchHidden"></matched-text></pre>
        </template>
        <p v-else-if="busy" role="status" class="portable-reading"><span class="wait-icon" aria-hidden="true"></span>正在读取预览…</p>
        <div v-if="previewIssue" :class="kind?'actions':'portable-reading'">
          <span class="error" role="alert">{{previewIssue.message}}</span>
          <button v-if="previewIssue.retry" type="button" class="btn soft" @click="retryPreview">重试预览</button>
        </div>
      </div>

      <template v-else-if="mode==='export'">
        <template v-if="!archive">
          <fieldset class="portable-stack" :disabled="busy">
            <strong>{{personal?'本账号的文件、媒体与个人资料':'已选 '+items.length+' 项，包含文件夹中的内容'}}</strong>
            <details v-if="!personal">
              <summary>核对所选项目</summary>
              <div class="portable-list">
                <div v-for="n in items" :key="n.id" class="portable-line">
                  <span v-if="drive.map[n.id]">{{drive.pathOf(drive.map[n.id].parent)}} / {{drive.map[n.id].name}}</span>
                  <span v-else class="error">原项目已移除，请重新选择。</span>
                </div>
              </div>
            </details>
            <p v-else class="muted">包含账号名称、配额、个人偏好与保存的记录。密码、会话和分享凭证不会导出。</p>
            <label class="line-between">版本范围
              <select v-model="versions">
                <option value="current">仅当前版本</option>
                <option value="all">当前与全部历史版本</option>
                <option value="history">仅历史版本</option>
              </select>
            </label>
            <label v-if="personal"><input v-model="extras" type="checkbox"> 包含回收站{{versions!=='history'?'和已上传待保存内容':''}}</label>
            <details class="portable-split">
            <summary>按大小分卷 · {{split?'每卷 '+split+' MiB':'不分卷'}}</summary>
            <label class="line-between">分卷大小
              <select v-model.number="split">
                <option :value="0">不分卷</option>
                <option v-for="n in [1,10,50,100,500,1024,2048,4096]" :key="n" :value="n">每卷 {{n}} MiB</option>
              </select>
            </label>
            </details>
            <strong>预计 {{exportSize.files}} 份文件 · 内容共 {{drive.bytes(exportSize.bytes)}}</strong>
            <small>附清单，记录名称、标签、描述、收藏和校验值。实况照片按两份原件导出。</small>
            <p class="notice">ZIP 未加密。临时包在关闭面板或 15 分钟后释放，已下载的副本由你保管。{{split?'请下载全部分卷。':''}}</p>
          </fieldset>
        </template>
        <template v-else>
          <div class="line-between"><strong>已生成 {{archive.files}} 份文件内容</strong><b>{{drive.bytes(archive.bytes)}}</b></div>
          <details><summary>清单 SHA-256</summary><code>{{archive.sha256}}</code></details>
          <p v-if="expires" class="error">导出包已到期，请重新生成。</p>
          <template v-else>
            <p class="notice">关闭面板、调整选项或到 {{drive.stamp(archive.expires)}}，临时包将释放。请在浏览器中确认下载完成。{{archive.parts>1?'请保存全部分卷，导入时同时选择。手工解压前需按序拼接为一个 ZIP。':''}}</p>
            <strong v-if="archive.parts>1" role="status">已请求 {{requestedParts.size}} / {{archive.parts}} 卷 · 剩余 {{archive.parts-requestedParts.size}} 卷</strong>
            <div class="portable-list">
              <a class="portable-line" v-for="i in archive.parts" :key="i" :href="partLink(i)" download @click="requestedParts.add(i)">
                <b>{{archive.parts===1?'下载导出包':'下载第 '+i+' / '+archive.parts+' 卷'}}</b>
                <small class="part-request" role="status">{{requestedParts.has(i)?'已请求':''}}</small><small>{{partSize(i)}}</small>
              </a>
            </div>
          </template>
        </template>
      </template>

      <template v-else-if="mode==='import'">
        <div class="actions">
          <input type="file" ref="picker" hidden multiple @change="readPackage">
          <button :disabled="busy" class="btn soft" @click="$refs.picker.click()">选择导出包或全部分卷</button>
          <small>在本机读取，确认前不写入网盘。导入的媒体保存在文件空间。</small>
        </div>
        <template v-if="digest">
          <details><summary>清单 SHA-256</summary><code>{{digest}}</code></details>
          <fieldset class="portable-stack" :disabled="busy">
            <label class="line-between">导入位置
              <select v-model.number="target">
                <option :value="0">我的文件</option>
                <option v-for="folder in drive.folders" :key="folder.id" :value="folder.id">{{drive.pathOf(folder.id)}}</option>
              </select>
            </label>
            <label><input type="checkbox" v-model="tree" @change="inspectPage=0"> 在新文件夹中保留包内目录结构</label>
            <label v-if="tree" class="line-between">新文件夹名称 <input v-model="folderName" maxlength="255"></label>
            <p class="muted">默认勾选当前文件。{{tree?'先创建目录，再上传。中途停止会保留已建目录。':'所有勾选项都放在所选位置。'}}历史、回收和待保存内容按独立新文件导入。现有文件、个人设置和分享不变，不恢复元数据。</p>
            <div class="actions">
              <input v-model="filter" type="search" placeholder="筛选导入路径" @input="inspectPage=0">
              <button @click="mark(true)">全选匹配项</button>
              <button @click="mark(false)">取消勾选</button>
              <button @click="resetImport">重置名称和勾选</button>
            </div>
            <div class="actions" v-if="conflicts.size">
              <small>只处理匹配的 {{matchedIssues.length}} / {{conflicts.size}} 项冲突</small>
              <button :disabled="!matchedIssues.length" @click="fixConflicts(true)">跳过冲突</button>
              <button :disabled="!matchedIssues.some(r=>conflicts.get(r.path)==='同名冲突')" @click="fixConflicts(false)">为同名项编号</button>
              <button v-if="filter" @click="filter='';inspectPage=0">清除筛选</button>
            </div>
            <div class="portable-list portable-import">
              <div v-for="r in visible" :key="r.path" class="portable-line" :class="{conflict:conflicts.has(r.path)}">
                <label><input type="checkbox" v-model="r.selected"> <span>{{r.path}}<small>{{r.folder?'文件夹':drive.bytes(r.data.size)}} <em>{{conflicts.get(r.path)}}</em></small></span></label>
                <input v-if="!r.folder" v-model="r.name" :disabled="!r.selected" maxlength="255" :aria-label="'导入名称 '+r.path">
              </div>
              <p class="muted" v-if="!visible.length">没有匹配的文件{{!tree?'。可开启保留目录结构来查看空目录。':''}}</p>
            </div>
            <div v-if="filtered.length>80" class="actions">
              <button @click="inspectPage--" :disabled="!inspectPage">上一页</button>
              {{inspectPage+1}} / {{Math.ceil(filtered.length/80)}}
              <button @click="inspectPage++" :disabled="(inspectPage+1)*80>=filtered.length">下一页</button>
            </div>
            <strong>已选 {{picked.length}} 项 · 预计占用 {{drive.bytes(total)}} · 可用 {{drive.bytes(drive.free)}}</strong>
            <p class="notice" v-if="total>drive.free">空间不足的文件会进入“上传空间”等待处理。</p>
            <p v-if="problem" class="error">{{problem}}</p>
          </fieldset>
        </template>
      </template>
      <p class="notice" v-if="note" role="status">{{note}}</p>
      <p class="error" v-if="error" role="alert">{{error}}</p>
    </section>
    <footer>
      <small v-if="mode==='preview'" class="original-request" role="status">{{originalRequested?'已请求下载，请在浏览器中核对。':''}}</small>
      <button v-if="archive" @click="editExport">调整导出选项</button>
      <button @click="close" :disabled="committing">{{archive?'释放并关闭':'关闭'}}</button>
      <a v-if="mode==='preview'" class="btn primary" :href="drive.url(file.current)" download @click="originalRequested=true">下载原件</a>
      <button v-if="mode==='export'&&(!archive||expires)" class="btn primary" @click="build" :disabled="busy">
        <span v-if="busy" class="wait-icon" aria-hidden="true"></span>{{busy?'正在校验和打包…':expires?'重新生成导出包':'生成导出包'}}
      </button>
      <button v-if="mode==='import'&&digest" class="btn primary" @click="importFiles" :disabled="busy||!!problem||!picked.length">{{busy?'正在处理…':'确认导入'}}</button>
    </footer>
  </template>
</dialog>`
  };
})();
