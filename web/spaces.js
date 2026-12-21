'use strict';
(() => {
  const images='.jpg,.jpeg,.png,.webp,.bmp,.gif,.heic,.heif';
  const companions='.mov,.mp4';
  const mediaAccept=images+','+companions+',.m4v,.webm,.mkv,.avi';
  const extension=name=>name.includes('.')?name.slice(name.lastIndexOf('.')).toLowerCase():'';
  const accepts=(types,name)=>types.split(',').includes(extension(name));
  function mediaFormat(name){
    const ext=extension(name);
    return ext==='.jpeg'?'.jpg':ext==='.heif'?'.heic':ext
  }
  function mediaTime(seconds,precise=false){
    if(!Number.isFinite(seconds)||seconds<0)return '';
    const millis=Math.round(seconds*1000),whole=Math.floor(millis/1000);
    const pad=n=>String(n).padStart(2,'0');
    const minutes=Math.floor(whole/60);
    const clock=(minutes>=60?Math.floor(minutes/60)+':'+pad(minutes%60):minutes)+':'+pad(whole%60);
    return precise&&millis%1000?clock+'.'+String(millis%1000).padStart(3,'0'):clock
  }
  window.mediaTime=mediaTime;
  const names={all:'全部',photos:'媒体空间',files:'文件空间'};
  const blankRange=()=>({spaceScope:'all',lifeScope:'active',albumScope:0,explicitSearch:false,searchOrigin:'files'});
  function conditions(group) {
    if(!group)return [];
    return group.items?group.items.flatMap(conditions):[group];
  }
  window.SpacesMixin={
    data:()=>({...blankRange(),trashScope:'all',activeAlbumId:0,photoFocus:0,photoTools:'',spaceNames:names,mediaAccept}),
    computed:{
      searchRange(){
        const {spaceScope,lifeScope,albumScope,explicitSearch,searchOrigin}=this;
        return {spaceScope,lifeScope,albumScope,explicitSearch,searchOrigin}
      },
      semanticTerms(){return new Set(conditions(this.filter).filter(t=>t.field==='semantic').map(t=>t.value.toLowerCase()))},
      hasStateFilter(){return conditions(this.filter).some(t=>t.field==='state')},
      albumById(){return Object.fromEntries((this.s.albums||[]).map(a=>[a.id,a]))},
      activeAlbum(){return this.albumById[this.activeAlbumId]},
      scopeMissing(){return this.scopeId&&(!this.map[this.scopeId]||this.map[this.scopeId].trash)},
      searchHint(){
        if(this.albumScope&&!this.albumById[this.albumScope])return '原相册已删除，请更换范围';
        if(this.scopeMissing)return '原文件夹不可用，请更换范围';
        const trash=this.page==='trash';
        const range=this.page==='photos'?{albumScope:this.activeAlbum?.id,spaceScope:'photos'}:
          trash?{spaceScope:this.trashScope}:this;
        const scope=this.viewRange(range);
        if(trash||this.lifeScope==='trash')return '在'+scope+'的回收站中搜索';
        return '在'+scope+'中搜索'+(this.lifeScope==='all'?'（含回收站）':'')
      },
      canAddToAlbum(){return this.pickedRows.length>0&&this.pickedRows.every(f=>f.photo&&!f.trash)},
      personById(){return Object.fromEntries((this.s.people||[]).map(p=>[p.id,p]))},
      canTransfer(){return this.pickedRows.length&&this.pickedRows.every(f=>!f.folder&&!f.trash&&accepts(mediaAccept,f.name)&&f.space===this.pickedRows[0].space)},
      transferDest(){return this.allFiles?names.photos:names.files},
      purgeTitle(){return '清空'+names[this.trashScope]+'回收站'},
      affectedRules(){
        return ['files','photos'].flatMap(space=>{
          const r=space==='photos'?this.s.photoRule:this.s.rule;
          return r?.enabled&&this.form.items?.some(f=>f.space===space)?[{...r,space}]:[];
        })
      }
    },
    methods:{
      mediaTime,
      resetRange(){Object.assign(this,blankRange(),{trashScope:'all',photoTools:'',photoFocus:0,activeAlbumId:0})},
      restoreRange(v){
        for(const [k,value] of Object.entries(blankRange()))this[k]=v[k]??value;
        if(this.searchOrigin==='photos')this.activeAlbumId=v.originAlbum??this.albumScope
      },
      viewRange(v){
        if(v.albumScope)return this.albumById[v.albumScope]?'相册「'+this.albumById[v.albumScope].name+'」':'原相册已删除';
        const folder=v.scope??v.scopeId;
        if(folder)return '「'+this.pathOf(folder)+'」及子目录';
        return v.spaceScope&&v.spaceScope!=='all'?names[v.spaceScope]:'全部空间'
      },
      searchPhotos(id=0){
        this.go('files');this.spaceScope='photos';this.albumScope=id||0;this.explicitSearch=true;this.searchOrigin='photos';
        this.activeAlbumId=this.albumScope;
        this.startFilter()
      },
      searchPerson(person){
        if(!person?.name||person.hidden)return;
        this.go('files');this.explicitSearch=true;this.searchOrigin='photos';
        this.filter={op:'and',not:false,items:[{field:'person',match:'exact',value:person.name,not:false}]}
      },
      manageMedia(n,faces=false){
        this.close();
        const panel=this.$refs.photoPreview||this.$refs.photos;
        const current=this.map[n.id];
        if(!panel||current?.trash||current?.current!==n.current||!(current?.photo||current?.media)){
          this.error='媒体已变化或不可用，请刷新后重新选择。';return
        }
        if(faces)panel.editFaces(current);
        else panel.editPhoto(current)
      },
      goTrash(space='all'){this.go('trash');this.trashScope=space;history.replaceState({...history.state,trashScope:space},'')},
      photoReports(){this.goSection('library','reports')},
      photoSmart(){this.goSection('library','smart')},
      addToAlbum(nodes){
        this.close();
        const panel=this.$refs.photoPreview||this.$refs.photos;
        if(!panel||nodes.some(n=>!n?.photo||this.map[n.id]?.rev!==n.rev||n.trash)){
          this.error='媒体已变化，请刷新后重新选择。';return
        }
        panel.showAlbumPicker(nodes)
      },
      pickPhotos(album){
        const input=this.$refs.photoPicker;
        input.dataset.album=String(album?.id||0);
        input.value='';input.click()
      },
      addPhotos(batch,album=0){
        if(!batch.length)return;
        const unsupported=batch.find(f=>!accepts(mediaAccept,f.name));
        if(unsupported){
          this.error='未开始上传。暂不支持“'+unsupported.name+'”。请选择 JPEG、PNG、GIF、WebP、BMP、HEIC/HEIF 图片或 MP4、MOV、M4V、WebM、MKV、AVI 视频。';return
        }
        this.enqueue(batch.map(file=>({file,parent:-1,album})))
      },
      canPairLive(t){return t.parent===-1&&accepts(images+','+companions,t.name)},
      pickLive(t,album){if(!t||this.canPairLive(t))this.$refs.spaces.live(t,album?.id||t?.album||0)},
      transfer(op,nodes){this.close();this.$refs.spaces.cross(op,nodes)},
      thumb(f){return '/api/thumb?version='+f.current},
      hitTitle(k,f){
        if(k==='content'&&(f.media||f.photo)?.video)return '视频文字或语音';
        return {path:'路径',description:'描述',tags:'标签',album:'相册',person:'人物',scene:'场景与物体',camera:'设备',place:'地点',semantic:'语义',picture:'以图搜图',time:'命中时间'}[k]||(f.engine==='ocr'?'图片文字':'正文')
      }
    }
  };
  const slot=(kind,title,accept)=>({kind,title,accept,file:null,id:0,key:uid()});
  window.SpaceDialog={
    props:['drive'],
    data:()=>({mode:'',items:[],slots:[],parent:0,album:0,busy:false,error:'',snapshot:null,step:'',pairIntent:null}),
    computed:{
      d(){return this.drive},
      toPhotos(){return !this.items[0]?.photo},
      albumMissing(){return this.album&&!this.d.albumById[this.album]},
      title(){return this.mode==='live'?'添加实况照片':(this.mode==='copy'?'复制':'移动')+'到'+(this.toPhotos?names.photos:names.files)},
      amount(){return this.mode==='live'?this.slots.reduce((n,s)=>n+(this.part(s)?.size||0),0):this.items.reduce((n,f)=>n+f.size,0)},
      extra(){return this.mode==='live'?this.slots.reduce((n,s)=>n+(!s.id&&s.file?s.file.size:0),0):this.mode==='copy'?this.amount:0},
      completedParts(){return this.slots.filter(s=>s.id&&this.part(s)?.status==='ready').length},
      staged(){return this.slots.some(s=>s.id)},
      unavailable(){return this.slots.some(s=>!this.part(s))&&!this.pairIntent},
      impact(){
        const related=this.items.filter(n=>n.photo);
        return [
          ['已加入相册',p=>p.albums.length],
          ['已修正时间或地点',p=>p.takenManual||p.locationManual]
        ].map(([label,test])=>[label,related.filter(n=>test(n.photo)).length])
          .filter(([,count])=>count).map(([label,count])=>count+' 项'+label).join(' · ')
      },
      conflicts(){
        if(!this.items.length)return [];
        const used=new Set(this.d.s.nodes.filter(n=>!n.trash&&n.parent===this.parent).map(n=>n.name));
        const history=new Set(this.d.s.versions.filter(v=>this.snapshot[v.node]?.current!==v.id).map(v=>v.node));
        return this.items.map(f=>{
          if(f.live)return '实况照片需一起打包下载两份原件，无法跨空间转移。';
          if(this.mode==='move'&&history.has(f.id))return '含历史版本，请改用复制当前版本。';
          if(this.d.map[f.id]?.rev!==f.rev)return '原件有变动，请重新选择。';
          if(mediaFormat(f.original)!==mediaFormat(f.name))return '请保留原件的格式和扩展名 '+extension(f.original)+'。';
          if(!this.toPhotos&&used.has(f.name))return '目标文件夹同名，请改名或换位置。';
          used.add(f.name);return ''
        })
      }
    },
    methods:{
      open(mode){
        Object.assign(this,{mode,error:'',step:'',snapshot:this.d.map});
        this.$nextTick(()=>openDriveDialog(this.$refs.dialog))
      },
      close(){if(!this.busy){this.$refs.dialog.close();this.items=[];this.slots=[];this.mode='';this.snapshot=null;this.pairIntent=null}},
      viewUploads(){this.close();this.d.goSection('tasks','uploads')},
      cross(op,nodes){
        this.items=nodes.map(f=>({...f,original:f.name}));
        this.album=0;this.parent=this.toPhotos?-1:0;this.open(op)
      },
      live(t,album){
        this.album=album;
        this.slots=[slot('image','静态图',images),slot('video','配套视频',companions)];
        if(t)this.slots.find(s=>accepts(s.accept,t.name)).id=t.id;
        this.open('live')
      },
      replace(s,file=null){
        if(file)s.id=0;
        Object.assign(s,{key:uid(),file,request:null});
        this.pairIntent=null;this.error=''
      },
      part(s){return s.id?this.d.uploadsById.get(s.id):s.file},
      waiting(s){return this.d.pending.filter(t=>t.status==='ready'&&t.parent===-1&&accepts(s.accept,t.name))},
      choose(s,e){
        const f=e.target.files[0];e.target.value='';if(!f)return;
        if(!accepts(s.accept,f.name)){this.error='请选择对应格式的'+s.title;return}
        this.replace(s,f)
      },
      async stage(s){
        this.step='正在处理'+s.title;
        const d=this.d;
        if(!s.id){
          s.request??={key:s.key,file:s.file,parent:-1,album:this.album,autoSave:false};
          try{s.id=(await d.createUpload(s.request)).id}
          catch(e){
            if(!e.unconfirmed&&!d.readError)s.request=null;
            throw e
          }
        }
        if(this.part(s)?.status==='uploading'&&s.file)await d.transferUpload(this.part(s),s.file);
        const t=this.part(s);
        if(t?.status!=='ready')throw Error((t&&d.uploadIssue(t))||'请在“上传空间”完成上传，或重新选择已校验的文件。');
        return {id:t.id,rev:t.rev}
      },
      async pair(){
        // A refresh after a lost reply may already show both tasks as saved.
        // Retry that exact pairing without staging or reserving either part again.
        if(!this.pairIntent)this.pairIntent={action:'livePair',album:this.album,image:await this.stage(this.slots[0]),
          video:await this.stage(this.slots[1]),confirm:true};
        return this.pairIntent
      },
      async submit(){
        if(this.busy)return;
        this.busy=true;this.error='';
        const d=this.d,live=this.mode==='live';
        try{
          const body=live?await this.pair():
            {action:'photoTransfer',move:this.mode==='move',parent:this.parent,album:this.album,parentRev:this.snapshot[this.parent]?.rev||0,confirm:true,
              items:this.items.map(({id,rev,name})=>({id,rev,name}))};
          this.step='正在提交';
          const result=await d.run(body,live?this.slots:this.items);
          d.unselect();this.busy=false;
          const title=this.title,album=d.albumById[this.album];
          this.close();
          if(live){
            if(!album||d.page!=='photos'||d.activeAlbumId!==album.id){d.go('photos');d.photoFocus=result.node}
            if(result.error){d.savedFeedback(result);return}
          }
          d.feedback(title+'已完成',result.count+' 项'+(album?' · 已加入相册「'+album.name+'」':''))
        }catch(e){
          if(this.album&&!e.unconfirmed&&!d.readError)await d.refresh();
          this.error=e.message+(live?' 可直接重试，或在上传空间核对两份原件。':' 请核对当前状态后重试。');
          this.$nextTick(()=>this.$refs.error?.scrollIntoView({block:'nearest'}))
        }finally{this.busy=false;this.step=''}
      }
    },
    template:`
    <dialog ref="dialog" class="space-dialog" aria-labelledby="space-title" @cancel.prevent="close">
      <form v-if="mode" @submit.prevent="submit">
        <div class="line-between"><h2 id="space-title">{{title}}</h2><button type="button" class="icon-btn" aria-label="关闭" @click="close" :disabled="busy"><ic n="X"></ic></button></div>
        <label v-if="toPhotos&&(d.s.albums.length||album)">目标相册
          <select v-model.number="album" :disabled="busy" @change="pairIntent=null">
            <option :value="0">仅保存到媒体库</option>
            <option v-if="albumMissing" :value="album" disabled>原相册已删除，请重新选择</option>
            <option v-for="a in d.s.albums" :key="a.id" :value="a.id">{{a.name}}</option>
          </select>
          <small v-if="albumMissing" class="error">相册已删除，请选择其他相册或仅保存到媒体库。</small>
          <small v-else-if="album">保存到媒体库，同时加入相册「{{d.albumById[album].name}}」。加入相册不增加用量。</small>
        </label>
        <template v-if="mode==='live'">
          <p>手动选取一张静态图和一段配套视频。两份原件校验后一起保存到媒体空间，分别计入配额。</p>
          <strong role="status">已校验 {{completedParts}} / 2 份原件</strong>
          <div v-for="s in slots" :key="s.kind" class="space-slot">
            <strong>{{s.title}} · {{s.kind==='image'?'JPEG、HEIC 等':'MOV、MP4'}}</strong>
            <label>选择本机{{s.title}}<input :disabled="busy" type="file" :accept="s.accept" @change="choose(s,$event)"></label>
            <label v-if="waiting(s).length">已校验的{{s.title}}
              <select v-model.number="s.id" :disabled="busy" @change="replace(s)">
                <option :value="0">选择本机文件</option>
                <option v-for="t in waiting(s)" :value="t.id">#{{t.id}} · {{t.name}} · {{d.bytes(t.size)}} · {{d.uploadLocation(t)}}</option>
              </select>
            </label>
            <template v-if="part(s)">
              <span>{{part(s).name}} · {{d.bytes(part(s).size)}} · {{s.id?d.status(part(s)):'等待上传'}}</span>
              <small v-if="s.id&&part(s).album!==album">该任务原目标为 {{d.uploadLocation(part(s))}}。配对后按上方选择保存。</small>
              <template v-if="s.id&&part(s).status==='uploading'">
                <progress :aria-label="s.title+'上传进度'" :max="part(s).size||1" :value="part(s).received"></progress>
                <button type="button" v-if="d.running[s.id]&&part(s).received<part(s).size"
                  @click="d.paused[s.id]=true" :disabled="d.paused[s.id]">{{d.paused[s.id]?'正在暂停…':'暂停上传'}}</button>
              </template>
            </template>
            <small v-else>{{s.id?'原任务已不可用，请重新选择':'尚未选择'}}</small>
          </div>
          <small>关闭或改选后，已上传的部分仍占用配额。可在上传空间继续、重新配对或放弃。HEIC 和 HEVC 的播放取决于浏览器。</small>
          <button v-if="!busy&&(staged||error)" type="button" class="link" @click="viewUploads">查看上传空间</button>
        </template>
        <template v-else>
          <p v-if="mode==='copy'">复制当前原件、描述和标签。副本单独计入配额，原件与分享不变。</p>
          <template v-else>
            <p class="notice">移动保留描述、标签、收藏和现有分享，配额不变。{{toPhotos?'有历史版本的文件请改用复制。':'将永久移除所选项目的相册关系和拍摄信息修正。'}}</p>
            <strong v-if="impact">{{impact}}</strong>
            <button v-if="!items.some(f=>f.live)" type="button" class="link" :disabled="busy" @click="mode='copy';error=''">改为复制并保留原件</button>
          </template>
          <small>同一账号内，内容相同的图片和视频共用分析结果与人物标记。</small>
          <label v-if="!toPhotos">目标文件夹<select v-model.number="parent" :disabled="busy"><option :value="0">我的文件</option><option v-for="f in d.folders" :value="f.id">{{d.pathOf(f.id)}}</option></select></label>
          <label v-for="(f,i) in items" :key="f.id">{{f.original}} · {{d.bytes(f.size)}}
            <input required :disabled="busy" v-model="f.name" maxlength="255" aria-label="目标名称">
            <span v-if="conflicts[i]" class="error">{{conflicts[i]}}</span>
          </label>
        </template>
        <p>原件合计 {{d.bytes(amount)}} · 新增占用 {{d.bytes(extra)}} · 可用 {{d.bytes(d.free)}}</p>
        <p class="error" v-if="extra>d.free">配额不足，请释放空间后重试。</p>
        <p v-if="error" class="error" role="alert" ref="error">{{error}}</p>
        <footer><button type="button" :disabled="busy" @click="close">{{staged?'稍后处理':'取消'}}</button>
          <button class="btn" :class="mode==='move'&&!toPhotos?'danger':'primary'" :disabled="busy||albumMissing||extra>d.free||conflicts.some(Boolean)||unavailable">{{busy?step:mode==='live'?'确认配对并保存':'确认'+title}}</button></footer>
      </form>
    </dialog>`
  }
})();
