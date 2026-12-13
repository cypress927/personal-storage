'use strict';
(() => {
  const pictures=/\.(jpe?g|png|gif|webp|bmp|heic|heif)$/i;
  const movies=/\.(mov|mp4)$/i;
  const names={all:'全部',photos:'照片空间',files:'文件空间'};
  const blankRange=()=>({spaceScope:'all',lifeScope:'active',albumScope:0,explicitSearch:false,searchOrigin:'files'});
  function conditions(group) {
    if(!group)return [];
    return group.items?group.items.flatMap(conditions):[group];
  }
  window.SpacesMixin={
    data:()=>({...blankRange(),trashScope:'all',photoFocus:0,photoTools:'',spaceNames:names}),
    computed:{
      searchRange(){
        const {spaceScope,lifeScope,albumScope,explicitSearch,searchOrigin}=this;
        return {spaceScope,lifeScope,albumScope,explicitSearch,searchOrigin}
      },
      semanticTerms(){return new Set(conditions(this.filter).filter(t=>t.field==='semantic').map(t=>t.value.toLowerCase()))},
      hasStateFilter(){return conditions(this.filter).some(t=>t.field==='state')},
      albumById(){return Object.fromEntries((this.s.albums||[]).map(a=>[a.id,a]))},
      personById(){return Object.fromEntries((this.s.people||[]).map(p=>[p.id,p]))},
      pickedRows(){return this.selection.map(id=>this.map[id]).filter(Boolean)},
      allRecycled(){return this.pickedRows.every(f=>f.trash)},
      hasRecycled(){return this.pickedRows.some(f=>f.trash)},
      allFiles(){return this.pickedRows.every(f=>!f.photo)},
      canTransfer(){return this.pickedRows.length&&this.pickedRows.every(f=>!f.folder&&!f.trash&&pictures.test(f.name)&&f.space===this.pickedRows[0].space)},
      transferDest(){return this.allFiles?'照片空间':'文件空间'},
      purgeTitle(){return '清空'+names[this.trashScope]+'回收站'},
      affectedRules(){
        return ['files','photos'].flatMap(space=>{
          const r=space==='photos'?this.s.photoRule:this.s.rule;
          return r?.enabled&&this.form.items?.some(f=>f.space===space)?[{...r,space}]:[];
        })
      }
    },
    methods:{
      resetRange(){Object.assign(this,blankRange(),{trashScope:'all',photoTools:'',photoFocus:0})},
      restoreRange(v){for(const [k,value] of Object.entries(blankRange()))this[k]=v[k]??value},
      searchPhotos(id=0){
        this.go('files');this.spaceScope='photos';this.albumScope=id||0;this.explicitSearch=true;this.searchOrigin='photos';
        this.startFilter()
      },
      goTrash(space='all'){this.go('trash');this.trashScope=space;history.replaceState({...history.state,trashScope:space},'')},
      photoReports(){this.go('library');this.photoTools='reports'},
      photoSmart(){this.go('library');this.photoTools='smart'},
      pickPhotos(){const input=this.$refs.photoPicker;input.value='';input.click()},
      addPhotos(batch){
        if(!batch.length)return;
        if(batch.some(f=>!pictures.test(f.name))){
          this.error='未开始上传。请选择 JPEG、PNG、GIF、WebP、BMP 或 HEIC/HEIF 图片。视频与静态图请用“添加实况照片”。';return
        }
        this.enqueue(batch,null,()=>-1)
      },
      pickLive(t){this.$refs.spaces.live(t)},
      transfer(op,nodes){this.close();this.$refs.spaces.cross(op,nodes)},
      thumb(f){return '/api/thumb?version='+f.current},
      hitTitle(k,f){return {path:'路径',description:'描述',tags:'标签',album:'相册',person:'人物',scene:'场景与物体',camera:'设备',place:'地点',semantic:'语义'}[k]||(f.engine==='ocr'?'图片文字':'正文')}
    }
  };
  const slot=(kind,title,accept)=>({kind,title,accept,file:null,id:0,key:uid()});
  window.SpaceDialog={
    props:['drive'],
    data:()=>({mode:'',items:[],slots:[],parent:0,busy:false,error:'',key:'',intent:'',step:''}),
    computed:{
      d(){return this.drive},
      toPhotos(){return !this.items[0]?.photo},
      title(){return this.mode==='live'?'添加实况照片':(this.mode==='copy'?'复制':'移动')+'到'+(this.toPhotos?'照片空间':'文件空间')},
      amount(){return this.mode==='live'?this.slots.reduce((n,s)=>n+(this.part(s)?.size||0),0):this.items.reduce((n,f)=>n+f.size,0)},
      extra(){return this.mode==='live'?this.slots.reduce((n,s)=>n+(!s.id&&s.file?s.file.size:0),0):this.mode==='copy'?this.amount:0},
      conflicts(){
        const used=new Set(this.d.s.nodes.filter(n=>!n.trash&&n.parent===this.parent).map(n=>n.name));
        return this.items.map(f=>{
          if(f.live)return '实况照片需一起打包下载两份原件，无法跨空间转移。';
          if(this.mode==='move'&&f.history)return '含历史版本，请改用复制当前版本。';
          if(this.d.map[f.id]?.rev!==f.rev)return '原件有变动，请重新选择。';
          if(!this.toPhotos&&used.has(f.name))return '目标文件夹同名，请改名或换位置。';
          used.add(f.name);return ''
        })
      }
    },
    methods:{
      open(mode){
        Object.assign(this,{mode,error:'',step:'',intent:'',key:uid()});
        this.$nextTick(()=>openDriveDialog(this.$refs.dialog))
      },
      close(){if(!this.busy){this.$refs.dialog.close();this.items=[];this.slots=[];this.mode=''}},
      cross(op,nodes){
        this.items=nodes.map(f=>({...f,original:f.name}));
        this.parent=this.toPhotos?-1:0;this.open(op)
      },
      live(t){
        this.slots=[slot('image','静态图','.jpg,.jpeg,.png,.webp,.bmp,.gif,.heic,.heif'),slot('video','配套视频','.mov,.mp4')];
        if(t)this.slots[movies.test(t.name)?1:0].id=t.id;
        this.open('live')
      },
      uidForSlot(){return uid()},
      part(s){return s.id?this.d.s.uploads.find(t=>t.id===s.id):s.file},
      waiting(s){return this.d.pending.filter(t=>t.status==='ready'&&t.parent===-1&&(s.kind==='image'?pictures:movies).test(t.name))},
      choose(s,e){
        const f=e.target.files[0];e.target.value='';if(!f)return;
        if(!(s.kind==='image'?pictures:movies).test(f.name)){this.error='请选择对应格式的'+s.title;return}
        Object.assign(s,{id:0,key:uid(),file:f});this.error=''
      },
      async stage(s){
        this.step='正在处理'+s.title;
        const d=this.d;
        if(!s.id){
          const t=await d.run({action:'createUpload',key:s.key,name:s.file.name,size:s.file.size,parent:-1,autoSave:false});
          s.id=t.id;files.set(t.id,s.file)
        }
        if(this.part(s)?.status==='uploading'&&files.has(s.id))await d.transferUpload(s.id,false);
        const t=this.part(s);
        if(t?.status!=='ready')throw Error(d.taskErrors[s.id]||'请在“任务与记录”完成上传，或重新选择已校验的文件。');
        return {id:t.id,rev:t.rev}
      },
      async submit(){
        if(this.busy)return;
        this.busy=true;this.error='';
        const d=this.d,live=this.mode==='live';
        try{
          const body=live?{action:'livePair',image:await this.stage(this.slots[0]),video:await this.stage(this.slots[1]),confirm:true}:
            {action:'photoTransfer',move:this.mode==='move',parent:this.parent,parentRev:d.map[this.parent]?.rev||0,confirm:true,
              items:this.items.map(({id,rev,name})=>({id,rev,name}))};
          this.step='正在提交';
          const intent=JSON.stringify(body);
          if(this.intent!==intent){this.key=uid();this.intent=intent}
          const result=await d.run({...body,key:this.key});
          d.unselect();this.busy=false;
          const title=this.title;
          this.close();
          if(live){d.go('photos');d.photoFocus=result.node}
          d.feedback(title+'已完成',result.count+' 项')
        }catch(e){
          this.error=e.message+(live?' 可在“任务与记录”核对结果，已校验但未保存的文件可重新配对。':' 请核对当前状态后重试。');
          this.$nextTick(()=>this.$refs.error?.scrollIntoView({block:'nearest'}))
        }finally{this.busy=false;this.step=''}
      }
    },
    template:`
    <dialog ref="dialog" class="space-dialog" aria-labelledby="space-title" @cancel.prevent="close">
      <form v-if="mode" @submit.prevent="submit">
        <div class="line-between"><h2 id="space-title">{{title}}</h2><button type="button" class="icon-btn" aria-label="关闭" @click="close" :disabled="busy"><ic n="X"></ic></button></div>
        <template v-if="mode==='live'">
          <p>选择同一张实况照片的两份原件，按你的选择配对。上传校验后一起保存，占用两份原件的配额。播放 HEIC 或 HEVC 取决于浏览器。</p>
          <div v-for="s in slots" :key="s.kind" class="space-slot">
            <strong>{{s.title}} · {{s.kind==='image'?'JPEG、HEIC 等':'MOV、MP4'}}</strong>
            <label>选择本机{{s.title}}<input :disabled="busy" type="file" :accept="s.accept" @change="choose(s,$event)"></label>
            <label v-if="waiting(s).length">已校验的{{s.title}}
              <select v-model.number="s.id" :disabled="busy" @change="s.file=null;s.key=uidForSlot()">
                <option :value="0">选择本机文件</option>
                <option v-for="t in waiting(s)" :value="t.id">#{{t.id}} · {{t.name}} · {{d.bytes(t.size)}}</option>
              </select>
            </label>
            <span v-if="part(s)">{{part(s).name}} · {{d.bytes(part(s).size)}} {{s.id?d.status(part(s)):''}}</span>
          </div>
        </template>
        <template v-else>
          <p v-if="mode==='copy'">仅复制当前原件、描述和标签。副本单独计入配额，原件与分享不变。</p>
          <p v-else class="notice">移动保留描述、标签、收藏和现有分享，配额不变。{{toPhotos?'有历史版本的文件请改用复制。':'将永久移除该照片的相册关系、人物、拍摄信息修正和照片分析结果。'}}</p>
          <label v-if="!toPhotos">目标文件夹<select v-model.number="parent" :disabled="busy"><option :value="0">我的文件</option><option v-for="f in d.folders" :value="f.id">{{d.pathOf(f.id)}}</option></select></label>
          <label v-for="(f,i) in items" :key="f.id">{{f.original}} · {{d.bytes(f.size)}}
            <input required :disabled="busy" v-model="f.name" maxlength="255" aria-label="目标名称">
            <span v-if="conflicts[i]" class="error">{{conflicts[i]}}</span>
          </label>
        </template>
        <p>原件合计 {{d.bytes(amount)}} · 新增占用 {{d.bytes(extra)}} · 可用 {{d.bytes(d.free)}}</p>
        <p class="error" v-if="extra>d.free">配额不足，请释放空间后重试。</p>
        <p v-if="error" class="error" role="alert" ref="error">{{error}}</p>
        <footer><button type="button" :disabled="busy" @click="close">取消</button>
          <button class="btn primary" :disabled="busy||extra>d.free||conflicts.some(Boolean)||slots.some(s=>!part(s))">{{busy?step:mode==='live'?'确认配对并保存':'确认'+title}}</button></footer>
      </form>
    </dialog>`
  }
})();
