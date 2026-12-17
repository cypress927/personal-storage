'use strict';
(()=>{
  // DateTimeOriginal lives in the TIFF EXIF subdirectory. Ignore filesystem
  // timestamps and incomplete dates instead of guessing the capture month.
  async function month(file){
    try{
      const d=new DataView(await file.slice(0,1024*1024).arrayBuffer());
      if(d.getUint16(0)!==0xffd8)return '';
      for(let p=2;p+10<=d.byteLength;){
        const tag=d.getUint16(p),len=d.getUint16(p+2);
        if(len<2||tag===0xffda||p+2+len>d.byteLength)return '';
        const start=p+10,end=p+2+len;
        if(tag===0xffe1&&d.getUint32(p+4)===0x45786966&&d.getUint16(p+8)===0){
          const le=d.getUint16(start)===0x4949;
          const u16=i=>d.getUint16(i,le),u32=i=>d.getUint32(i,le);
          if(u16(start+2)!==42)return '';
          function field(at,key){
            const n=u16(at);
            if(at+2+12*n>end)return 0;
            for(let j=0;j<n;j++){
              const entry=at+2+12*j;
              if(u16(entry)===key)return start+u32(entry+8)
            }
            return 0
          }
          const dir=field(start+u32(start+4),0x8769);
          const date=dir&&field(dir,0x9003);
          if(!date||date+10>end)return '';
          const s=String.fromCharCode(...new Uint8Array(d.buffer,date,10));
          if(/^([1-9]\d{3}):(0[1-9]|1[0-2]):(0[1-9]|[12]\d|3[01])$/.test(s))return s.slice(0,7).replace(':','-');
        }
        p=end;
      }
    }catch{/* missing or malformed metadata is an explicit pending choice */}
    return ''
  }
  async function collect(entry,path,out){
    if(entry.isFile){
      const file=await new Promise((resolve,reject)=>entry.file(resolve,reject));
      out.push({file,path});return
    }
    if(!entry.isDirectory)return;
    const reader=entry.createReader();
    while(true){
      const entries=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));
      if(!entries.length)return;
      for(const child of entries)await collect(child,path?path+'/'+entry.name:entry.name,out);
    }
  }
  window.IntakePanel={
    props:['drive'],
    data:()=>({mode:'',busy:false,serial:0,parent:0,rev:0,records:[],status:'',issue:'',auto:true,versions:false,saving:false,requestKey:''}),
    computed:{
      d(){return this.drive},
      plan(){
        const files=new Map(),content=new Set(),dirs=new Map([['',this.parent]]);
        for(const n of this.d.s.nodes){
          if(n.trash)continue;
          files.set(n.parent+'/'+n.name,n);
          if(n.hash)content.add(n.hash)
        }
        // A missing directory has no children yet. Parent -1 is the photo library.
        const lookup=(dir,name)=>dir===null?undefined:files.get(dir+'/'+name);
        const included=new Set(),rows=[];
        let unchanged=0,duplicates=0,bytes=0;
        for(const r of this.records){
          const path=this.mode==='photos'?r.month.replace('-','/'):r.path;
          let dir=this.parent,prefix='',blocked=false;
          if(path)for(const part of path.split('/')){
            prefix=prefix?prefix+'/'+part:part;
            if(dirs.has(prefix)){dir=dirs.get(prefix);continue}
            const hit=lookup(dir,part);
            if(hit&&!hit.folder){blocked=true;break}
            dir=hit?.id??null;dirs.set(prefix,dir)
          }
          const old=lookup(dir,r.file.name),missing=this.mode==='photos'&&!r.month;
          if(!blocked&&!missing&&old?.hash===r.hash){unchanged++;continue}
          const dup=content.has(r.hash);
          const unique=path+'/'+r.file.name;
          const conflict=included.has(unique);
          const target=old&&!old.folder&&!conflict?old:null;
          const allow=!blocked&&!missing&&r.checked;
          if(allow){
            if(dup)duplicates++;
            bytes+=r.file.size;included.add(unique);content.add(r.hash)
          }
          const label=blocked?'目录被同名文件占用':missing?'请指定月份或跳过':conflict||old?.folder?'名称冲突，上传后处理':target?'内容有变化':'新增';
          rows.push({r,path,target,allow,blocked,missing,label,dup})
        }
        return {rows,unchanged,duplicates,bytes,chosen:rows.filter(x=>x.allow)}
      }
    },
    methods:{
      open(){
        this.serial++;this.status='';this.issue='';this.busy=false;this.records=[];this.mode='start';
        this.parent=this.d.folder;this.rev=this.d.map[this.parent]?.rev||0;
        this.auto=this.d.s.settings.autoSave;this.versions=false;this.requestKey=uid();
        this.$nextTick(()=>{if(this.mode)openDriveDialog(this.$refs.box)})
      },
      close(){if(this.saving)return;this.serial++;this.records=[];this.mode='';this.$refs.box.close()},
      picked(e,mode){
        const files=Array.from(e.target.files);e.target.value='';
        if(files.length)this.review(files,mode)
      },
      async drop(data){
        const entries=[...data.items].map(i=>i.webkitGetAsEntry?.()).filter(Boolean);
        const files=[...data.files];
        if(!entries.some(x=>x.isDirectory)){
          if(files.length===1)this.d.enqueue(files,null);
          else if(files.length)this.review(files,'files');
          return
        }
        this.open();const serial=this.serial;this.status='正在读取拖入的目录…';this.busy=true;
        const batch=[];
        try{
          for(const entry of entries)await collect(entry,'',batch);
          if(serial===this.serial)this.review(batch,'folder')
        }catch{if(serial===this.serial){this.issue='读取未完成，请使用文件夹选择器重试。';this.busy=false}}
      },
      async review(batch,mode){
        if(!this.$refs.box.open)this.open();
        this.mode=mode;this.busy=true;this.records=[];this.issue='';
        const serial=++this.serial,records=[];
        try{
          for(const entry of batch){
            const file=entry.file||entry;
            this.status='正在核对 '+(records.length+1)+' / '+batch.length+' · '+file.name;
            const path=entry.path??(file.webkitRelativePath||'').split('/').slice(0,-1).join('/');
            const taken=mode==='photos'?await month(file):'';
            const hash=await driveHash(file,()=>this.serial!==serial);
            if(serial!==this.serial)return;
            records.push({file,hash,path,month:taken,automatic:!!taken,checked:true})
          }
          this.records=records;
        }catch(e){if(serial===this.serial){this.mode='start';this.issue='核对失败，请重新选择文件。'+e.message}}
        finally{if(serial===this.serial){this.busy=false;this.status=''}}
      },
      async submit(){
        if(this.saving||this.busy||!this.plan.chosen.length)return;
        this.saving=true;this.issue='';
        try{
          const selected=this.plan.chosen;
          const paths=[...new Set(selected.map(x=>x.path))];
          let folders={'':this.parent};
          if(paths.some(Boolean)){
            const result=await this.d.run({action:'ensurePaths',paths,parent:this.parent,parentRev:this.rev,key:this.requestKey});
            folders=result.folders
          }
          const links=new Map(selected.map(x=>[x.r.file,x]));
          this.d.enqueue([...links.keys()],file=>this.versions?links.get(file).target:null,file=>folders[links.get(file).path],this.auto);
          this.saving=false;this.close();this.d.feedback('已加入上传队列',links.size+' 项');
        }catch(e){this.issue=e.message}
        finally{this.saving=false}
      }
    },
    template:`<dialog class="lib-dialog" ref="box" @cancel.prevent="close">
      <div class="stack">
        <div class="line-between"><h2>{{mode==='start'?'增量导入与照片归档':mode==='photos'?'按拍摄日期归档':'核对导入清单'}}</h2><button class="icon-btn" aria-label="关闭" :disabled="saving" @click="close"><ic n="X"></ic></button></div>
        <div class="muted">目标位置 · {{d.pathOf(parent)}}</div>
        <template v-if="busy"><p role="status">{{status}}</p></template>
        <template v-else-if="mode==='start'">
          <p>在本机比对文件内容。同一路径、同名且内容相同的文件将自动跳过。空目录不会导入。</p>
          <div class="actions"><button @click="$refs.folder.click()">增量导入文件夹</button><button @click="$refs.files.click()">增量导入文件</button></div>
          <input ref="folder" hidden type="file" multiple webkitdirectory @change="picked($event,'folder')">
          <input ref="files" hidden type="file" multiple @change="picked($event,'files')">
          <hr><h3>按拍摄日期归档</h3>
          <p>读取 JPEG 的 EXIF 拍摄年月，按“年 / 月”归档。没有拍摄时间的照片单独列出，可指定月份或跳过。</p>
          <input ref="photos" hidden type="file" multiple accept="image/*" @change="picked($event,'photos')">
          <div><button @click="$refs.photos.click()">选择照片</button></div>
        </template>
        <template v-else-if="mode">
          <p>共 {{records.length}} 项 · 跳过未变化 {{plan.unchanged}} 项 · 待上传 {{plan.chosen.length}} 项 · {{d.bytes(plan.bytes)}}，其中 {{plan.duplicates}} 项与其他文件内容相同，仍按逻辑大小计量。</p>
          <p class="notice" v-if="plan.bytes>d.free">超过剩余配额 {{d.bytes(plan.bytes-d.free)}}。空间不足的任务会等待申请，不会覆盖原件。</p>
          <div class="lib-list">
            <div class="lib-row" v-for="(x,i) in plan.rows" :key="i">
              <input type="checkbox" v-model="x.r.checked" :disabled="x.blocked||x.missing||saving" :aria-label="'导入 '+x.r.file.name">
              <div class="flex1">{{x.path?x.path+'/':''}}{{x.r.file.name}}<small>{{x.label}} · {{d.bytes(x.r.file.size)}} {{x.dup?' · 内容重复':''}}</small></div>
              <input v-if="mode==='photos'&&!x.r.automatic" type="month" v-model="x.r.month" aria-label="指定归档月份" :disabled="saving">
            </div>
          </div>
          <p v-if="!plan.rows.length">没有新增或变化的文件。</p>
          <label v-if="plan.rows.some(x=>x.target)"><input type="checkbox" v-model="versions" :disabled="saving">将变化项作为原文件的新版本，未勾选时同名冲突留在上传空间处理</label>
          <label><input type="checkbox" v-model="auto" :disabled="saving">上传完成后自动保存（仅本批）</label>
          <small>先准备缺少的目录，再独立上传。中途取消上传会保留已建目录，可以手动移入回收站。</small>
        </template>
        <p class="error" v-if="issue">{{issue}}</p>
        <div class="actions"><button @click="close" :disabled="saving">{{busy?'停止核对':'关闭'}}</button>
        <button class="primary btn" :disabled="saving||!plan.chosen.length" v-if="!busy&&mode!=='start'" @click="submit">{{saving?'准备中…':'开始上传 '+plan.chosen.length+' 项'}}</button></div>
      </div>
    </dialog>`
  };
})();
