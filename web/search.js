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
  const media=f=>f.photo||f.media;
  const mediaFields={scene:'scenes',person:'faces',place:'geo',camera:'meta'};
  function recordTimes(out,frames,accept){
    for(const frame of frames||[])if(accept(frame)) (out.times??=[]).push(frame.time);
  }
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
  function compile(q,filter,drive,semantic) {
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
        else if(field==='live')test=f=>media(f)&&!media(f).video?String(!!f.live)===value:null;
        else if(field==='taken')test=f=>{
          const date=media(f)?.taken?.slice(0,10);
          return date?(match==='gte'?date>=value:date<=value):null;
        };
        else if(field==='semantic')test=(f,c,out)=>{
          const p=media(f),result=semantic.get(value)?.[p?.source];
          if(!p||!drive.s.photoSettings.semantic||!result)return null;
          if(!result.matched)return false;
          if(!negative){
            out.semantic='相似度 '+result.score.toFixed(3);
            if(p.video)(out.times??=[]).push(...result.times);
          }
          return true;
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
          const content=['content','any','visual','speech'].includes(field);
          const fields=field==='any'?['name','description','tags']:content?[]:[field];
          const idx=content?terms.push({value,match,field,highlight:!negative})-1:-1;
          test=(f,c,out)=>{
            const p=media(f);
            if(field==='path'&&f.photo||field==='album'&&!f.photo||mediaFields[field]&&!p||
               field==='speech'&&!p?.video||field==='visual'&&f.engine!=='ocr')return null;
            let found=false,unknown=false;
            if(p){
              const visibleName=id=>{
                const person=drive.personById[id];
                return person&&!person.hidden?person.name:'';
              };
              const values={
                album:p.albums.map(id=>drive.albumById[id]?.name),
                person:p.people.map(visibleName),scene:p.scenes,place:window.photoLocation(p),camera:[p.camera]
              };
              const hit=x=>x&&compare(x,match,value);
              for(const key of field==='any'?Object.keys(values):[field]){
                if(!Object.hasOwn(values,key))continue;
                const valueHit=values[key].find(hit);
                if(valueHit){
                  if(!negative){
                    out[key]=excerpt(valueHit,value);
                    if(p.video&&key==='person')recordTimes(out,p.faces,f=>f.box?.length===4&&!f.ignored&&hit(visibleName(f.person)));
                    if(p.video&&key==='scene')recordTimes(out,p.sceneFrames,f=>f.value.some(hit));
                  }
                  found=true;
                }else if(mediaFields[key]&&!(key==='place'&&p.locationManual)){
                  const state=p.index[mediaFields[key]];
                  if(state!=='ready'&&!(field==='any'&&state==='off'))unknown=true;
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
              if(!negative&&c.snippet){
                out.content=c.snippet;
                if(p?.video)(out.times??=[]).push(...(c.times||[]));
              }
              found=true;
            }
            if(!found&&content){
              // A pending extractor makes a negative result inconclusive, even
              // when another extractor has already returned no matches.
              const speech=field!=='visual'&&p?.video&&p.index.speech!=='off';
              const body=field!=='speech'&&f.engine&&f.index!=='off';
              if(speech&&!c?.ready.includes('speech')||body&&!c?.ready.some(k=>k!=='speech'))unknown=true;
              if(!speech&&!body&&field!=='any')unknown=true;
            }
            if(!found&&unknown)return null;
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

  // A preview can outlive the search page (notably when opening Photos).
  // Attach a hit only to the owner, item and immutable version that matched.
  window.validPreviewHit=(drive,f,hit)=>(
    f&&!f.trash&&f.id===hit?.id&&f.current===hit.version&&drive.user?.id===hit.owner&&
    (hit.times?.length?drive.s.photoSettings.epoch===hit.mediaEpoch&&drive.map[f.id]?.rev===hit.rev:drive.s.settings[hit.engine])&&
    drive.s.indexEpoch===hit.epoch&&drive.map[f.id]?.current===hit.version&&
    !drive.map[f.id].trash&&drive.map[f.id].engine===hit.engine
  )?hit:null;

  window.MatchControls={
    props:{count:Number,index:Number,hidden:Boolean,locate:String,loading:Boolean},
    emits:['step','locate','toggle'],
    template:`
      <div class="actions match-controls">
        <strong aria-live="polite">匹配 {{index+1}} / {{count}}</strong>
        <button type="button" :disabled="loading||count<2" @click="$emit('step',-1)">上一处</button>
        <button type="button" :disabled="loading||count<2" @click="$emit('step',1)">下一处</button>
        <button type="button" class="soft" :disabled="loading" @click="$emit('locate')">{{locate}}</button>
        <button type="button" class="link" :disabled="loading" @click="$emit('toggle')">{{hidden?'显示高亮':'隐藏高亮'}}</button>
      </div>`
  };

  // The overlay and bitmap use the SAME transformed rectangle. This keeps
  // the OCR coordinates independent of letterboxing, zoom and rotation.
  const SearchImage={
    components:{MatchControls:window.MatchControls},
    props:{src:String,alt:String,hit:Object,preview:Boolean,photo:Boolean},
    emits:['ready','error','interact'],
    data:()=>({natural:null,viewport:null,observer:null,zoom:1,rotation:0,hidden:false,index:0,failed:false}),
    computed:{
      boxes(){return this.hit?.boxes||[]},
      layout(){
        if(!this.natural||!this.viewport)return null;
        const swap=this.rotation%180!==0,[w,h]=this.natural,[vw,vh]=this.viewport;
        const fit=Math.min(vw/(swap?h:w),vh/(swap?w:h),this.preview&&!this.photo?1:Infinity);
        const width=w*fit*this.zoom,height=h*fit*this.zoom;
        return {
          frame:{width:(swap?height:width)+'px',height:(swap?width:height)+'px'},
          image:{width:width+'px',height:height+'px',transform:'translate(-50%,-50%) rotate('+this.rotation+'deg)'}
        }
      }
    },
    watch:{
      layout(){if(this.preview&&this.zoom>1)this.center()},
      src(){this.observer?.disconnect();this.natural=null;this.failed=false},
      hit(){this.index=0;this.hidden=false}
    },
    beforeUnmount(){this.observer?.disconnect()},
    methods:{
      // A previous image may finish after the viewer moves on or closes.
      // Only the mounted bitmap owns the loading state and slideshow clock.
      ready(e){
        if(e.target!==this.$refs.image)return;
        this.natural=[e.target.naturalWidth,e.target.naturalHeight];
        const box=this.$refs.viewport;
        const measure=()=>{
          const pad=this.preview?28:0;
          this.viewport=[Math.max(1,box.clientWidth-pad),Math.max(1,box.clientHeight-pad)]
        };
        measure();
        this.observer?.disconnect();
        this.observer=Vue.markRaw(new ResizeObserver(measure));
        this.observer.observe(box);
        this.$emit('ready')
      },
      loadError(e){
        if(e.target!==this.$refs.image)return;
        this.observer?.disconnect();
        this.natural=null;
        this.failed=true;
        this.$emit('error')
      },
      position([x,y,w,h]){
        return {left:x*100+'%',top:y*100+'%',width:w*100+'%',height:h*100+'%'}
      },
      center(reveal=false){
        this.$nextTick(()=>{
          const view=this.$refs.viewport;
          const mark=view?.querySelector('.ocr-current');
          if(!mark)return;
          if(reveal)view.scrollIntoView({block:'nearest'});
          const area=view.getBoundingClientRect(),box=mark.getBoundingClientRect();
          view.scrollLeft+=box.left+box.width/2-area.left-view.clientWidth/2;
          view.scrollTop+=box.top+box.height/2-area.top-view.clientHeight/2
        })
      },
      step(by){
        this.hidden=false;
        this.index=(this.index+by+this.boxes.length)%this.boxes.length;
        this.center(true)
      },
      locate(){
        this.hidden=false;
        const [,,w,h]=this.boxes[this.index];
        const frame=this.layout.frame,swap=this.rotation%180!==0;
        const scale=Math.min(this.viewport[0]/(parseFloat(frame.width)*(swap?h:w)),
          this.viewport[1]/(parseFloat(frame.height)*(swap?w:h)));
        this.zoom=Math.min(8,Math.max(1,scale*this.zoom*.72));
        this.center(true)
      }
    },
    template:`
      <template v-if="preview">
        <div class="actions match-zoom" @click="$emit('interact')">
          <button type="button" @click="zoom=Math.max(0.25,zoom/1.25)" :disabled="!layout||zoom<=0.25">缩小</button>
          <span>{{Math.round(100*zoom)}}%</span>
          <button type="button" @click="zoom=Math.min(8,zoom*1.25)" :disabled="!layout||zoom>=8">放大</button>
          <button type="button" :disabled="!layout" @click="rotation=(rotation+270)%360">左转</button>
          <button type="button" :disabled="!layout" @click="rotation=(rotation+90)%360">右转</button>
          <button type="button" :disabled="!layout" @click="rotation=0;zoom=1" class="link">适应窗口</button>
        </div>
        <match-controls v-if="boxes.length" :count="boxes.length" :index="index" :loading="!layout"
          :hidden="hidden" locate="定位放大" @click="$emit('interact')"
          @step="step" @toggle="hidden=!hidden" @locate="locate"></match-controls>
        <small v-else-if="hit&&!boxes.length" class="muted">图片文字已匹配，但暂无可靠的文字位置。{{hit.snippet}}</small>
      </template>
      <div ref="viewport" class="match-viewport" :class="{'portable-canvas':preview,'ph-frame':photo,'match-thumb':!preview}">
        <span v-if="failed" class="image-state" role="status">
          <template v-if="preview">
            图片加载失败，可重试或下载{{photo?'原图':'原件'}}查看。
            <button type="button" class="btn soft" @click="failed=false;$emit('interact')">重试预览</button>
          </template>
          <template v-else>无法预览</template>
        </span>
        <div v-else class="match-frame" :style="layout?.frame">
          <span v-if="preview&&!layout" class="image-state" role="status"><span class="wait-icon" aria-hidden="true"></span>正在加载图片…</span>
          <img ref="image" :key="src" :src="src" :alt="alt" :style="layout?.image||{visibility:'hidden'}" :loading="preview?'eager':'lazy'"
            @load="ready" @error="loadError">
          <span v-if="layout&&boxes.length&&!hidden" class="ocr-layer" :style="layout.image" aria-hidden="true">
            <span v-for="(box,i) in boxes" :key="i" :style="position(box)" class="ocr-region"
              :class="{'ocr-current':preview&&index===i}"></span>
          </span>
        </div>
      </div>`
  };
  window.SearchImage=SearchImage;

  window.DriveSearch={
    components:{SearchImage},
    data:()=>({previewHits:{},hitCriteria:'',hitEpoch:null,
      filter:null,editingFilters:false,searchSeq:0,searchDelay:null,searchBusy:false,searchError:'',
      matches:{},words:[],indexChanged:false}),
    computed:{
      searching(){return !!this.query.trim()||!!this.filter||!!this.visualQuery||this.explicitSearch},
      criteria(){return this.searching?JSON.stringify([this.query.trim(),this.filter,this.scopeId,this.spaceScope,this.albumScope,this.lifeScope,
        this.visualQuery?.id,this.visualQuery&&this.s.photoSettings.epoch]):''},
      summary(){return this.filter?window.describeFilters(this.filter):''},
      indexFailed(){return (this.s.nodes||[]).filter(f=>f.index==='failed')},
      textSummary(){
        const counts={ready:0,pending:0,failed:0},seen=new Set();
        for(const f of this.s.nodes||[]){
          if(!f.indexKey||seen.has(f.indexKey))continue;
          seen.add(f.indexKey);
          counts[f.index]++;
        }
        return counts
      }
    },
    watch:{
      criteria(){
        if(this.$refs.main)this.$refs.main.scrollTop=0;
        if(this.searching)this.unselect();
        this.scheduleSearch(150)
      },
    },
    methods:{
      previewHit(f){
        if(!this.searching||this.hitCriteria!==this.criteria)return null;
        return window.validPreviewHit(this,f,this.previewHits[f.id])
      },
      startFilter(){this.editingFilters=true;this.$nextTick(()=>openDriveDialog(this.$refs.filterBox))},
      closeFilter(){this.$refs.filterBox?.close();this.editingFilters=false},
      applyFilter(tree){this.closeFilter();this.filter=tree;this.searchChange();if(this.hasStateFilter)this.lifeScope='all'},
      resetSearch(){
        const origin=this.searchOrigin,album=this.activeAlbum;
        if(origin==='trash')this.goTrash(this.spaceScope);
        else if(origin==='photos'){this.go('photos');this.activeAlbumId=album?.id||0}
        else this.go('files',this.folder);
        this.scheduleSearch(0)
      },
      scheduleSearch(delay=0){
        clearTimeout(this.searchDelay);
        const seq=++this.searchSeq;
        this.searchError='';this.indexChanged=false;
        if(!this.searching||!this.user){this.hitCriteria='';this.matches={};this.previewHits={};this.words=[];this.searchBusy=false;return}
        // Keep the rows in place during a same-query refresh (e.g. saving
        // playback progress). A new query or changed index must start clean.
        this.searchBusy=this.hitCriteria!==this.criteria||this.hitEpoch!==this.s.indexEpoch;
        this.searchDelay=setTimeout(()=>this.findMatches(seq),delay);
      },
      async findMatches(seq){
        try{
          const visual=this.visualQuery?await this.visualMatches():null;
          if(seq!==this.searchSeq)return;
          const scores={},semantic=new Map();
          for(const text of this.semanticTerms){
            if(!this.s.photoSettings.semantic)throw Error('语义索引已关闭，可在管理员 → 媒体索引开启');
            semantic.set(text,await DriveVision.semantic(text,this.lifeScope!=='active'));
            if(seq!==this.searchSeq)return;
          }
          const {terms,words,matches}=compile(this.query.trim(),this.filter,this,semantic);
          const data=terms.length&&(this.s.settings.documents||this.s.settings.ocr||this.s.photoSettings.speech)?await request('/api/search',{terms,trash:this.lifeScope!=='active'}):[];
          if(seq!==this.searchSeq)return;
          const content=new Map(data.map(x=>[x.id,x])),result={},locations={};
          for(const f of this.s.nodes){
            if(f.trash&&f.trash!==f.id)continue;
            if(this.lifeScope!=='all'&&!!f.trash!==(this.lifeScope==='trash'))continue;
            if(this.spaceScope!=='all'&&f.space!==this.spaceScope)continue;
            if(this.albumScope&&!f.photo?.albums.includes(this.albumScope))continue;
            if(this.scopeId&&!this.ancestors(f.parent).some(p=>p.id===this.scopeId))continue;
            const hit=visual?.matches[media(f)?.source];
            if(visual&&!hit)continue;
            const c=content.get(f.id),out={};
            if(matches({...f,path:this.pathOf(f.parent)},c?.version===f.current?c:null,out)!==true)continue;
            if(hit){
              // In automatic mode a matching frame outranks semantic
              // neighbours. The displayed score always stays unmodified.
              scores[f.id]=hit.score+(hit.kind==='same'?1:0);
              out.picture=this.visualSummary(hit)
            }
            // The first visual hit is the strongest one, even when another
            // positive filter matches an earlier point in the same video.
            const times=[...new Set([...(hit?.times||[]),...(out.times||[]).sort((a,b)=>a-b)])];
            delete out.times;
            if(times.length)out.time=times.slice(0,3).map(t=>window.mediaTime(t,true)).join(' · ')+(times.length>3?' 等 '+times.length+' 处':'');
            result[f.id]=out;
            if((out.content||times.length)&&!f.trash){
              const matched=out.content?c.hits.map(i=>terms[i]).filter(t=>t?.highlight):[];
              if(matched.length||times.length)locations[f.id]=Vue.markRaw({owner:this.user.id,id:f.id,version:f.current,
                engine:f.engine,epoch:this.s.indexEpoch,terms:matched,boxes:c?.boxes||[],snippet:out.content||'',
                times,mediaEpoch:this.s.photoSettings.epoch,rev:f.rev})
            }
          }
          this.previewHits=locations;this.hitCriteria=this.criteria;this.hitEpoch=this.s.indexEpoch;
          this.visualInfo=visual;this.visualScores=scores;
          this.matches=result;this.words=words;
          this.keepSelection(id=>!!result[id]);
        }catch(e){if(seq===this.searchSeq){this.searchError=e.message;this.visualInfo=null;this.hitCriteria='';this.matches={};this.previewHits={};this.unselect()}}
        finally{if(seq===this.searchSeq)this.searchBusy=false}
      },
      showLocation(f){
        this.rememberSearch();
        this.locate(f)
      },
    }
  };
})();
