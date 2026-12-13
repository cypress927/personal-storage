'use strict';
(() => {
  const types={
    image:'jpg jpeg png gif bmp webp heic heif tiff tif avif svg',
    audio:'mp3 wav ogg m4a flac aac opus',video:'mp4 mov webm mkv avi m4v wmv',
    archive:'zip 7z rar tar gz xz bz2 tgz',
    document:'doc dot docx docm xls xlsx xlsm ppt pptx pptm ppsx odt ods odp pdf txt rtf md markdown csv tsv html htm json log epub xml'
  };
  const extensionMap=Object.fromEntries(Object.entries(types).flatMap(([key,v])=>v.split(' ').map(e=>[e,key])));
  const category=f=>f.folder?'folder':(f.name.includes('.')&&extensionMap[f.name.split('.').pop().toLowerCase()]|| (f.engine==='documents'?'document':'other'));
  const compare=(s,match,value)=>{
    s=(s||'').toLowerCase();
    if(match==='prefix')return s.startsWith(value);
    if(match==='suffix')return s.endsWith(value);
    return match==='exact'?s===value:s.includes(value);
  };
  const excerpt=(s,word)=>{
    const pos=s.toLowerCase().indexOf(word);
    const start=Math.max(0,pos-30),end=pos+word.length+70;
    return (start?'…':'')+s.slice(start,end)+(end<s.length?'…':'');
  };
  // Keep the expression in the browser. Only its content predicates require
  // the server. Unknown text (pending or failed) cannot satisfy a negation.
  function compile(q,filter,drive,embeddings) {
    const terms=[], words=new Set();
    function rule(r,inverted=false){
      const negative=!!r.not!==inverted;
      let test;
      if(r.items){
        const children=r.items.map(item=>rule(item,negative)),any=r.op==='or';
        test=(f,c,out)=>{
          const results=children.map(fn=>fn(f,c,out));
          return results.includes(any)?any:results.includes(null)?null:!any;
        };
      } else {
        const field=r.field,match=r.match,value=r.value.toLowerCase();
        if(field==='space')test=f=>f.space===value;
        else if(field==='state')test=f=>(f.trash?'trash':'active')===value;
        else if(field==='live')test=f=>f.photo?String(!!f.live)===value:null;
        else if(field==='taken')test=f=>{
          const date=f.photo?.taken?.slice(0,10);
          return date?(match==='gte'?date>=value:date<=value):null;
        };
        else if(field==='semantic')test=(f,c,out)=>{
          if(!f.photo?.semantic?.length||!drive.s.photoSettings.semantic)return null;
          const score=DriveVision.score(f.photo.semantic,embeddings.get(value));
          if(!negative)out.semantic='相似度 '+score.toFixed(3);
          return score>=DriveVision.threshold;
        };
        else if(field==='type')test=f=>category(f)===value;
        else if(field==='shared')test=f=>!f.folder&&String(f.shares>0)===value;
        else if(field==='favorite')test=f=>String(f.fav)===value;
        else if(field==='size')test=f=>!f.folder&&(match==='gte'?f.size>=Number(value):f.size<=Number(value));
        else if(field==='modified'){
          const start=new Date(value+'T00:00:00'),end=new Date(start);
          end.setDate(start.getDate()+1);
          test=f=>match==='gte'?1000*f.modified>=+start:1000*f.modified<+end;
        }else{
          if(!negative)words.add(r.value);
          const content=field==='content'||field==='any';
          const fields=field==='any'?['name','description','tags']:field==='content'?[]:[field];
          const idx=content?terms.push({value,match,highlight:!negative})-1:-1;
          test=(f,c,out)=>{
            if(field==='path'&&f.photo)return null;
            if(['album','person','scene','camera','place'].includes(field)&&!f.photo)return null;
            let found=false,unknown=false;
            const p=f.photo;
            if(p){
              const values={
                album:p.albums.map(id=>drive.albumById[id]?.name),
                person:p.people.map(id=>drive.personById[id]).filter(x=>x&&!x.hidden).map(x=>x.name),
                scene:p.scenes,place:window.photoLocation(p),camera:[p.camera]
              };
              for(const key of field==='any'?Object.keys(values):[field]){
                if(!values[key])continue;
                const valueHit=values[key].find(x=>x&&compare(x,match,value));
                if(valueHit){
                  if(!negative)out[key]=excerpt(valueHit,value);
                  found=true;
                }else if(({scene:'scenes',person:'faces',place:'geo'})[key]&&
                  p.index[({scene:'scenes',person:'faces',place:'geo'})[key]]!=='ready'&&!(key==='place'&&p.locationManual)){
                  if(field!=='any'||p.index[({scene:'scenes',person:'faces',place:'geo'})[key]]!=='off')unknown=true;
                }
              }
            }
            for(const k of fields){
              if(['album','person','scene','camera','place'].includes(k))continue;
              if(compare(f[k],match,value)){
                found=true;
                if(!negative&&k!=='name'&&!out[k])out[k]=excerpt(f[k],value);
              }
            }
            if(content&&c?.hits.includes(idx)){
              if(!negative&&c.snippet)out.content=c.snippet;
              found=true;
            }
            if(!found&&(unknown||(content&&f.engine&&!c&&!(f.index==='off'&&field==='any'))))return null;
            return found;
          };
        }
      }
      if(!r.not)return test;
      return (...args)=>{const v=test(...args);return v===null?null:!v};
    }
    const items=[];
    if(q)items.push({field:'any',value:q,match:'contains'});
    if(filter)items.push(filter);
    const matches=rule({op:'and',items});
    return {terms,words:[...words],matches};
  }

  // Render Vue text nodes, including for HTML-looking filenames and snippets.
  window.MarkHits={
    props:{text:String,words:Array},
    render(){
      const text=this.text||'';
      if(!this.words?.length)return text;
      const tokens=[...this.words].sort((a,b)=>b.length-a.length).map(w=>w.replace(/[.*+?^$()|[\]{}\\]/g,'\\$&'));
      return text.split(new RegExp('('+tokens.join('|')+')','giu')).map((s,i)=>i%2?Vue.h('mark',s):s);
    }
  };

  let worker=null,library=null;
  const stopOCR=()=>{if(worker){worker.terminate();worker=null}};
  function loadEngine(){
    if(!library)library=new Promise((resolve,reject)=>{
      const script=document.createElement('script');
      script.src='/ocr/tesseract.min.js';
      script.onload=resolve;
      script.onerror=()=>{library=null;reject(new Error('无法加载本机文字识别引擎'))};
      document.head.appendChild(script);
    });
    return library;
  }
  async function recognize(file){
    if(file.size>32*1024*1024)throw new Error('图片超过 32 MiB 的识别上限');
    const res=await fetch('/api/download?version='+file.current,{cache:'no-store'});
    if(!res.ok)throw new Error('无法读取当前图片');
    const bitmap=await createImageBitmap(await res.blob());
    const canvas=document.createElement('canvas');
    try{
      const scale=Math.min(1,3200/Math.max(bitmap.width,bitmap.height));
      canvas.width=Math.max(1,Math.round(bitmap.width*scale));
      canvas.height=Math.max(1,Math.round(bitmap.height*scale));
      const ctx=canvas.getContext('2d');
      ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
    }finally{bitmap.close()}
    await loadEngine();
    if(!worker){
      const path=location.origin+'/ocr/';
      worker=await Tesseract.createWorker(['chi_sim','eng'],1,{
        langPath:path,corePath:path+'tesseract-core-lstm.wasm.js',workerPath:path+'worker.min.js',
        workerBlobURL:false,cacheMethod:'none',gzip:true,errorHandler:()=>{}
      });
      await worker.setParameters({tessedit_pageseg_mode:'11'});
    }
    const result=await worker.recognize(canvas);
    const text=result.data.text.replace(/(\p{Script=Han})[ \t]+(?=\p{Script=Han})/gu,'$1').trim();
    if(new TextEncoder().encode(text).length>524288)throw new Error('图片文字超过 512 KiB');
    return text;
  }

  window.DriveSearch={
    data:()=>({filter:null,editingFilters:false,searchSeq:0,searchDelay:null,searchBusy:false,searchError:'',
      matches:{},words:[],indexBusy:0,indexPaused:'',indexTimer:null,indexChanged:false}),
    computed:{
      searching(){return !!this.query.trim()||!!this.filter||this.explicitSearch},
      criteria(){return this.searching?JSON.stringify([this.query.trim(),this.filter,this.scopeId,this.spaceScope,this.albumScope,this.lifeScope]):''},
      summary(){return this.filter?window.describeFilters(this.filter):''},
      toIndex(){return (this.s.nodes||[]).filter(f=>!f.trash&&f.index==='pending')},
      indexFailed(){return (this.s.nodes||[]).filter(f=>f.index==='failed')},
      indexedCount(){return (this.s.nodes||[]).filter(f=>f.index==='ready').length}
    },
    watch:{
      criteria(){
        if(this.$refs.main)this.$refs.main.scrollTop=0;
        this.unselect();this.scheduleSearch(150)
      },
    },
    methods:{
      startFilter(){this.editingFilters=true;this.$nextTick(()=>openDriveDialog(this.$refs.filterBox))},
      closeFilter(){this.$refs.filterBox?.close();this.editingFilters=false},
      applyFilter(tree){this.closeFilter();this.filter=tree;this.searchChange();if(this.hasStateFilter)this.lifeScope='all'},
      resetSearch(){
        const origin=this.searchOrigin;
        if(origin==='trash')this.goTrash(this.spaceScope);
        else this.go(origin==='photos'?'photos':'files',this.folder);
        this.scheduleSearch(0)
      },
      scheduleSearch(delay=0){
        clearTimeout(this.searchDelay);
        const seq=++this.searchSeq;
        this.searchError='';this.indexChanged=false;
        if(!this.searching||!this.user){this.matches={};this.words=[];this.searchBusy=false;return}
        this.searchBusy=true;
        this.searchDelay=setTimeout(()=>this.findMatches(seq),delay);
      },
      async findMatches(seq){
        try{
          const embeddings=new Map();
          for(const text of this.semanticTerms){
            if(!this.s.photoSettings.semantic)throw Error('语义索引已关闭，可在管理员 → 照片索引开启');
            embeddings.set(text,await DriveVision.text(text));
            if(seq!==this.searchSeq)return;
          }
          const {terms,words,matches}=compile(this.query.trim(),this.filter,this,embeddings);
          const data=terms.length&&(this.s.settings.documents||this.s.settings.ocr)?await request('/api/search',{terms,trash:this.lifeScope!=='active'}):[];
          if(seq!==this.searchSeq)return;
          const content=new Map(data.map(x=>[x.id,x])),result={};
          for(const f of this.s.nodes){
            if(f.trash&&f.trash!==f.id)continue;
            if(this.lifeScope!=='all'&&!!f.trash!==(this.lifeScope==='trash'))continue;
            if(this.spaceScope!=='all'&&f.space!==this.spaceScope)continue;
            if(this.albumScope&&!f.photo?.albums.includes(this.albumScope))continue;
            if(this.scopeId&&!this.ancestors(f.parent).some(p=>p.id===this.scopeId))continue;
            const c=content.get(f.id),out={};
            if(matches({...f,path:this.pathOf(f.parent)},c?.version===f.current?c:null,out)===true)result[f.id]=out;
          }
          this.matches=result;this.words=words;
          this.selection=this.selection.filter(id=>result[id]);
        }catch(e){if(seq===this.searchSeq){this.searchError=e.message;this.matches={}}}
        finally{if(seq===this.searchSeq)this.searchBusy=false}
      },
      showLocation(f){
        const state={...this.searchRange,scopeId:this.scopeId,query:this.query,filter:this.filter&&JSON.parse(JSON.stringify(this.filter)),folder:this.folder};
        history.replaceState({...history.state,driveSearch:state},'');
        if(f.trash||f.photo){this.locate(f);return}
        this.go('files',f.parent);
        this.$nextTick(()=>{
          this.selection=[f.id];this.mobileDetail=false;
          this.$nextTick(()=>{
            const row=document.querySelector('[data-node="'+f.id+'"]');
            if(row){row.focus({preventScroll:true});row.scrollIntoView({block:'center'})}
          });
        });
      },
      queueIndex(){
        clearTimeout(this.indexTimer);
        if(!this.user||this.indexBusy||this.indexPaused)return;
        if(!this.toIndex.length){stopOCR();return}
        this.indexTimer=setTimeout(()=>this.indexOne(this.toIndex[0]),100);
      },
      async indexOne(f,retry=false){
        if(!f||this.indexBusy)return;
        const epoch=this.s.indexEpoch;
        const v={id:f.id,version:f.current,name:f.name,epoch,retry};
        this.indexBusy=f.id;this.indexPaused='';
        try{
          if(f.engine==='ocr'){
            let timer;
            try{
              v.text=await Promise.race([recognize(f),new Promise((_,reject)=>{
                timer=setTimeout(()=>reject(new Error('识别超时，请重试')),90000)
              })]);
            }catch(e){stopOCR();v.failure=e.message||'无法识别图片，请检查文件格式'}
            finally{clearTimeout(timer)}
          }
          const result=await request('/api/index',v);
          const current=this.map[f.id];
          if(current?.current===v.version&&current.name===v.name&&this.s.indexEpoch===epoch){
            current.index=result.error?'failed':'ready';current.indexError=result.error;
            if(this.searching){
              if(this.selection.length||this.mode||this.editingFilters||this.rows.length||this.searchBusy){
                this.indexChanged=true;
              } else if(!this.toIndex.length)this.scheduleSearch();
              else this.indexChanged=true;
            }
            if(retry)this.feedback(result.error?'未能提取文字':'已更新文字索引',f.name);
          }
        }catch(e){
          if(this.s.indexEpoch===epoch&&this.map[f.id]?.current===v.version&&this.map[f.id].name===f.name)
            this.indexPaused=e.message;
        }finally{
          this.indexBusy=0;
          if(this.indexPaused||!this.toIndex.length)stopOCR();
          this.queueIndex();
        }
      },
      async retryIndex(){this.indexPaused='';await this.refresh()},
    }
  };
})();
