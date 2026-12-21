(() => {
  'use strict';
  const hasGPS = p => Number.isFinite(p?.lat) && Number.isFinite(p?.lng);
  const radians = deg => Math.PI * deg / 180;
  function distance(a,b) {
    const y = Math.sin(radians(a.lat - b.lat) / 2), x = Math.sin(radians(a.lng - b.lng) / 2);
    return 12742 * Math.asin(Math.sqrt(Math.min(1,
      y*y + x*x * Math.cos(radians(a.lat)) * Math.cos(radians(b.lat)))));
  }
  // Only infer nearby place names; never claim administrative boundaries.
  const places = new Map();
  for (const [lat,lng,country,region,city] of window.photoWorld.places) {
    const band = Math.floor(lat);
    if(!places.has(band)) places.set(band,[]);
    places.get(band).push({lat,lng,country,region,city});
  }
  const known = new WeakMap();
  function nearby(p) {
    if (!hasGPS(p)) return null;
    if (known.has(p)) return known.get(p);
    let best = null, limit = 50;
    for (let k=Math.floor(p.lat)-1;k<=Math.floor(p.lat)+1;k++) {
      for(const place of places.get(k)||[]) {
        const km = distance(place,p);
        if (km < limit) { limit = km; best = place }
      }
    }
    known.set(p,best);
    return best;
  }
  window.photoLocation = p => {
    const near=p?.index?.geo==='off'?null:nearby(p);
    return [...new Set([near?.country,near?.region,near?.city,p?.place].filter(Boolean))];
  };
  const coords = p => hasGPS(p) ? p.lat.toFixed(5)+'°, '+p.lng.toFixed(5)+'°' : '';
  const clip = (v,lo,hi) => Math.max(lo,Math.min(hi,v));
  const fold = v => (v+540)%360-180;
  const media = n => n?.photo||n?.media;
  const isVideo = n => !!media(n)?.video;
  const kindName = n => isVideo(n)?'视频':'照片';
  const titles = {
    album:'新建相册', editAlbum:'编辑相册', add:'添加到相册', pick:'从媒体库添加', move:'移动到其他相册', remove:'从相册移除', deleteAlbum:'删除相册',
    person:'新建人物', editPerson:'编辑人物', merge:'合并人物', deletePerson:'删除人物',
    faces:'标记与纠正人物', view:'查看照片'
  };
  const tabs = {all:'媒体库',albums:'相册',people:'人物',places:'地点',scenes:'场景与物体',stars:'收藏'};
  const byId = (items,id) => items.find(x=>x.id===id);
  const revision = ({id,rev}) => ({id,rev});
  const albumActions = ['add','pick','move','remove'];
  const personName = p => p?.name || (p ? '未命名人物 '+p.id : '未指定人物');
  const initialMap = () => ({lat:0, lng:0, scale:1, inFrame:false, radius:false, km:50,
    latitude:'',longitude:'',field:'city',place:''});
  const initialTime = () => ({unit:'month',field:'taken',oldest:false,year:''});

  // The map is a local equirectangular projection. Repeating the coastline at
  // either edge lets photos and searches stay together at the antimeridian.
  const LocalMap = {
    props:['points','area'],
    emits:['set','choose'],
    data:()=>({coast:window.photoWorld.coast}),
    computed:{
      frame(){
        const {lat,lng,scale}=this.area;
        return [10*(180+lng)-1800/scale,10*(90-lat)-900/scale,3600/scale,1800/scale].join(' ')
      },
      pins(){
        const {lat,lng,scale}=this.area;
        const pins=new Map();
        for(const n of this.points){
          if(!hasGPS(n.photo)) continue;
          const x=50+fold(n.photo.lng-lng)*scale/3.6, y=50-(n.photo.lat-lat)*scale/1.8;
          if(x<0||x>100||y<0||y>100) continue;
          const key=Math.round(x/7)+','+Math.round(y/12);
          if(!pins.has(key))pins.set(key,{key,x,y,n,count:0});
          pins.get(key).count++
        }
        return [...pins.values()]
      }
    },
    methods:{
      shift(dx=0,dy=0,mul=1){
        const a=this.area;
        this.$emit('set',a.lat+dy*45/a.scale,a.lng+dx*90/a.scale,a.scale*mul);
      },
      point(e) {
        const b=e.currentTarget.getBoundingClientRect(),a=this.area;
        this.$emit('set',a.lat+180*(.5-(e.clientY-b.top)/b.height)/a.scale,
          a.lng+360*((e.clientX-b.left)/b.width-.5)/a.scale,a.scale*2);
      },
      choose(pin) {
        const a=pin.n.photo;
        if(pin.count>1&&this.area.scale<512)this.$emit('set',a.lat,a.lng,this.area.scale*4);
        else this.$emit('choose',a)
      }
    },
    template:`
      <div class="pm-wrap">
        <div class="pm-chart" @click="point" aria-label="离线媒体分布图">
          <svg :viewBox="frame" preserveAspectRatio="none" aria-hidden="true">
            <path v-for="offset in [-3600,0,3600]" :key="offset" fill-rule="evenodd" :d="coast" :transform="'translate('+offset+')'"/>
          </svg>
          <button type="button" v-for="pin in pins" :key="pin.key" class="pm-dot"
            :style="{left:'clamp(24px,'+pin.x+'%,100% - 24px)',top:'clamp(16px,'+pin.y+'%,100% - 16px)'}" :title="pin.n.name" :aria-label="pin.n.name+' 附近 '+pin.count+' 项'" @click.stop="choose(pin)">{{pin.count}}</button>
        </div>
        <div class="actions pm-tools">
          <button @click="shift(0,0,.5)" :disabled="area.scale===1">缩小</button>
          <button @click="shift(0,0,2)" :disabled="area.scale>=512">放大</button>
          <button v-for="(a,i) in [[-1,0],[1,0],[0,1],[0,-1]]" :key="i" :aria-label="['向西','向东','向北','向南'][i]" @click="shift(...a)" :disabled="area.scale===1">{{['←','→','↑','↓'][i]}}</button>
          <button @click="$emit('set',0,0,1)">显示全球</button>
          <small>中心 {{area.lat.toFixed(3)}}°, {{area.lng.toFixed(3)}}° · {{area.scale}}×</small>
        </div>
      </div>`
  };

  // Never open the original video just to display a wall or album cover.
  const MediaThumb = {
    props:['item','drive','glyph'],
    computed:{
      video(){return isVideo(this.item)},
      src(){
        const state=this.drive.s;
        return this.item&&state.photoSettings.thumbs&&(!this.video||state.mediaTools?.video)
          ? this.drive.thumb(this.item):''
      }
    },
    template:`
      <ic :n="glyph||(video?'Video':'Image')"></ic>
      <img v-if="src" :key="src" loading="lazy" decoding="async" alt="" :src="src" @error="$event.target.hidden=true">`
  };

  // Face boxes use the original bitmap. Selecting a face changes the form,
  // but must not reload its image or move the other targets.
  const Portrait = {
    props:['src','item','selected'], emits:['select'],
    data:()=>({state:'loading'}),
    template:`
      <div class="ph-portrait-stage">
        <div v-if="state==='failed'" class="actions">
          <p role="alert">浏览器无法显示这张照片，仍可手动标记人物。</p>
          <button type="button" @click="state='loading'">重试预览</button>
        </div>
        <template v-else>
          <small v-if="state==='loading'" role="status"><span class="wait-icon" aria-hidden="true"></span>正在加载图片…</small>
          <div class="ph-portrait" v-show="state==='ready'">
            <img :src="src" :alt="item.name" @load="state='ready'" @error="state='failed'">
            <template v-for="(face,i) in (item.photo||item.media).faces" :key="face.id">
              <button type="button" v-if="face.box?.length===4" :class="{current:face.id===selected}"
                :style="{left:face.box[0]*100+'%',top:face.box[1]*100+'%',width:face.box[2]*100+'%',height:face.box[3]*100+'%'}"
                :aria-label="'人脸区域 '+(i+1)" @click="$emit('select',face)">{{i+1}}</button>
            </template>
          </div>
        </template>
      </div>`
  };
  // Inline review is deliberately independent of playback history. For face
  // correction, the SVG and native player both fit by the frame's aspect ratio.
  const ReviewVideo = {
    props:['src','face','live'], emits:['play'],
    data:()=>({state:'loading',frame:'',marked:false}),
    computed:{
      title(){return this.live?'实况视频':'视频'},
      waiting(){return ['loading','buffering'].includes(this.state)},
      status(){
        const name=this.title;
        return {loading:'正在加载'+name+'…',ready:name+'已就绪',buffering:'正在缓冲'+name+'…',
          playing:'正在播放'+name,paused:name+'已暂停',ended:name+'已播完'}[this.state]
      }
    },
    watch:{face(){this.seek()}},
    beforeUnmount(){
      const video=this.$refs.video;
      if(!video)return;
      video.pause();
      video.removeAttribute('src');
      video.load()
    },
    methods:{
      pause(){this.$refs.video?.pause()},
      seek(){
        const video=this.$refs.video;
        this.marked=false;
        if(!video?.readyState||!Number.isFinite(this.face?.time))return;
        video.pause();
        video.currentTime=this.face.time;
        this.mark()
      },
      mark(){
        const video=this.$refs.video;
        this.marked=!!(video?.paused&&!video.seeking&&this.frame&&this.face?.box?.length===4&&
          Math.abs(video.currentTime-this.face.time)<.05)
      },
      update(event,state){
        const video=this.$refs.video;
        if(video!==event.target||this.state==='failed')return;
        if(state==='ready'&&!video.paused||state==='buffering'&&video.paused)return;
        if(state==='ready'){
          this.frame=video.videoWidth&&video.videoHeight?'0 0 '+video.videoWidth+' '+video.videoHeight:'';
          this.seek()
        }
        if(event.type==='play'){this.marked=false;this.$emit('play')}
        this.state=state
      }
    },
    template:`
      <div class="ph-live-panel">
        <div v-if="state==='failed'" class="ph-live-error">
          <p role="alert">浏览器无法播放{{title}}。请重试，或下载原件在本机查看。</p>
          <button type="button" @click="state='loading'">重试加载视频</button>
        </div>
        <template v-else>
          <div class="ph-review">
            <video ref="video" controls playsinline preload="metadata" :src="src" :aria-label="title"
              @loadedmetadata="update($event,'ready')" @play="update($event,'buffering')"
              @seeking="marked=false" @seeked="mark" @waiting="update($event,'buffering')" @playing="update($event,'playing')"
              @pause="update($event,'paused')" @ended="update($event,'ended')" @error="update($event,'failed')"></video>
            <svg v-if="marked&&face" :viewBox="frame" aria-hidden="true">
              <rect :x="face.box[0]*100+'%'" :y="face.box[1]*100+'%'" :width="face.box[2]*100+'%'" :height="face.box[3]*100+'%'" vector-effect="non-scaling-stroke"/>
            </svg>
          </div>
          <div class="actions">
            <small role="status"><span v-if="waiting" class="wait-icon" aria-hidden="true"></span>{{status}}</small>
            <button v-if="Number.isFinite(face?.time)" class="link" type="button" :disabled="waiting" @click="seek">回到标记时间</button>
          </div>
        </template>
      </div>`
  };
  window.PhotoLibrary = {
    props:{drive:{type:Object,required:true},previewOnly:Boolean},
    components:{LocalMap,Portrait,ReviewVideo,MediaThumb,SearchImage:window.SearchImage},
    data(){return {
      tabs,titles,tab:this.drive.activeAlbum?'albums':'all',personId:0,scene:'',showHidden:false,mediaType:'all',
      area:initialMap(),...initialTime(),timeOptions:false,moreActions:false,
      mode:'',form:{},problem:'',busy:false,playing:false,timer:0,expanded:false,
      imageState:'loading',slideMs:4200,downloadNotice:''
    }},
    computed:{
      d(){return this.drive},
      photos(){return this.d.s.nodes.filter(n=>n.photo&&!n.trash)},
      albums(){return this.d.s.albums||[]},
      people(){return this.d.s.people||[]},
      repeatedNames(){
        const seen=new Set(),repeated=new Set();
        for(const p of this.people){
          const name=p.name.toLowerCase();
          if(seen.has(name))repeated.add(name);
          seen.add(name)
        }
        return repeated
      },
      opts(){return this.d.s.photoSettings||{}},
      analysisNotice(){
        const kind={people:'faces',scenes:'scenes'}[this.tab];
        if(!kind||!this.opts[kind])return '';
        const stats=this.d.photoSummary?.counts[kind];
        if(!stats)return '';
        const missing=this.d.photoMissing?.includes(kind==='faces'?'faces':'clip');
        const lines=[];
        if(missing)lines.push('本机模型尚未就绪');
        if(stats.pending)lines.push(stats.pending+' 项待分析');
        if(stats.error)lines.push(stats.error+' 项分析失败');
        return lines.join(' · ')
      },
      album(){return this.d.activeAlbum},
      albumItems(){
        const x=this.form;
        return this.mode==='pick'?x.items.filter(n=>x.selected.has(n.id)):x.items
      },
      pickerMatches(){
        const {items,selectedOnly,query}=this.form;
        const needle=query.trim().toLowerCase();
        return (selectedOnly?this.albumItems:items).filter(n=>n.name.toLowerCase().includes(needle))
      },
      alreadyInTarget(){
        return this.albumItems.filter(n=>n.photo.albums.includes(this.form.album)).length
      },
      person(){return byId(this.people,this.personId)},
      scenes(){return this.grouped(p=>p.scenes)},
      albumsById(){return this.grouped(p=>p.albums)},
      // Identities span both spaces. File references remain in their own list
      // and cannot accidentally become album members or a wall selection.
      peopleById(){return this.grouped(p=>p.people,this.d.s.nodes.filter(n=>!n.trash&&media(n)))},
      personFiles(){return (this.peopleById.get(this.personId)||[]).filter(n=>!n.photo)},
      albumCards(){return this.cards(this.albums,this.albumsById)},
      personCards(){return this.cards(this.people,this.peopleById).filter(c=>this.showHidden||!c.hidden)},
      hasHidden(){return this.people.some(p=>p.hidden)},
      placeCards(){
        const counts = this.grouped(p=>[this.placeName(p)]);
        return [...counts].map(([name,items])=>({name,count:items.length})).sort((a,b)=>b.count-a.count);
      },
      sceneCards(){
        return [...this.scenes].map(([name,items])=>({name,cover:items[0],count:items.length})).sort((a,b)=>b.count-a.count)
      },
      viewing(){
        return this.tab==='albums'?!!this.album:this.tab==='people'?!!this.person:this.tab==='scenes'?!!this.scene:true
      },
      groupTitle(){
        if(this.tab==='albums')return this.album?.name;
        if(this.tab==='people')return this.person&&personName(this.person);
        if(this.tab==='scenes')return this.scene;
        return this.tabs[this.tab]
      },
      members(){
        if(this.tab==='stars')return this.photos.filter(n=>n.fav);
        if(this.tab==='albums')return this.albumsById.get(this.album?.id)||[];
        if(this.tab==='people')return (this.peopleById.get(this.personId)||[]).filter(n=>n.photo);
        if(this.tab==='scenes')return this.scenes.get(this.scene)||[];
        if(this.tab==='places')return this.photos.filter(n=>this.inArea(n.photo));
        return this.photos
      },
      byType(){
        if(this.mediaType==='all')return this.members;
        return this.members.filter(n=>this.mediaType==='live'?n.live:this.mediaType==='video'?isVideo(n):!isVideo(n))
      },
      years(){ return [...new Set(this.byType.map(n=>this.date(n).slice(0,4)))].sort().reverse() },
      timeLabel(){
        return [this.year&&this.year+' 年',this.field==='taken'?'拍摄时间':'上传时间',
          {year:'按年',month:'按月',day:'按日'}[this.unit],this.oldest?'最早优先':'最新优先'].filter(Boolean).join(' · ')
      },
      visible(){
        if(this.previewOnly)return [];
        const dates=this.byType.map(n=>({n,date:this.date(n)})).filter(x=>x.date.startsWith(this.year));
        dates.sort((a,b)=>(this.oldest?1:-1)*(a.date.localeCompare(b.date)||a.n.id-b.n.id));
        return dates.map(x=>x.n)
      },
      slides(){return (this.previewOnly?this.d.rows:this.visible).filter(n=>n.photo&&!n.trash&&!isVideo(n))},
      groups(){
        const size={year:4,month:7,day:10}[this.unit], groups=new Map();
        for(const n of this.visible){
          const key=this.date(n).slice(0,size);
          if(!groups.has(key))groups.set(key,[]);
          groups.get(key).push(n)
        }
        return [...groups.entries()]
      },
      chosen(){return this.d.pickedRows.filter(n=>!n.trash&&n.parent===-1)},
      allChecked(){return this.visible.length>0&&this.visible.every(n=>this.d.selectedIds.has(n.id))},
      item(){
        const n=this.d.map[this.form.id];
        if(!media(n)||n.trash||(this.form.current&&n.current!==this.form.current))return null;
        return n
      },
      info(){return media(this.item)},
      original(){return this.info?.video?'原视频':'原图'},
      copies(){
        const source=this.info?.source;
        return source==null?1:this.d.s.nodes.filter(n=>media(n)?.source===source).length
      },
      hit(){return window.validPreviewHit(this.d,this.item,this.form.hit)},
      slide(){return this.playing&&this.imageState==='ready'&&this.item?.current},
      metaChanged(){
        if(this.mode!=='meta'||!this.item?.photo)return false;
        const p=this.item.photo,f=this.form;
        return f.resetLocation||f.resetDate||f.clearLocation||f.taken!==(p.taken||'')||
          f.place!==(p.place||'')||f.lat!==(p.lat??'')||f.lng!==(p.lng??'')
      },
      groupChanged(){
        const x=this.form;
        if(this.mode!=='editAlbum'&&this.mode!=='editPerson')return false;
        return x.name!==x.startName||x.cover!==x.originalCover||x.hidden!==x.startHidden||x.position!==x.startPosition
      },
      coverChoices(){
        return (this.mode==='editAlbum'?this.albumsById:this.peopleById).get(this.form.id)||[]
      },
      activeFace(){return this.info?.faces?.find(f=>f.id===this.form.face)},
      activePerson(){return this.d.personById[this.activeFace?.person]},
      faceChanged(){
        const x=this.form;
        return this.mode==='faces'&&(x.act!=='assign'||x.person!==(this.activeFace?.person||0)||!!x.name)
      },
      dialogTitle(){return this.mode==='meta'?(this.item?kindName(this.item)+'详情':'媒体详情'):this.titles[this.mode]},
      readOnly(){return this.mode==='view'||(this.mode==='meta'&&!this.item?.photo)},
      formButton(){
        return ({add:'添加',pick:'添加',move:'移动',remove:'移除',deleteAlbum:'删除相册',deletePerson:'删除人物',merge:'合并人物',
          person:'创建人物',album:'创建相册',faces:'保存标记'})[this.mode]||'保存'
      },
      risky(){return ['deleteAlbum','deletePerson','merge'].includes(this.mode)||this.form.act==='delete'},
      coordinatesOK(){
        const a=this.area;
        return [a.latitude,a.longitude,a.km].every(n=>n!==''&&Number.isFinite(+n))&&Math.abs(a.latitude)<=90&&Math.abs(a.longitude)<=180&&+a.km>0
      }
    },
    watch:{
      // The embedded viewer borrows the file browser's results. It must
      // never reconcile a mixed selection against the photo wall.
      visible(rows){if(!this.previewOnly)this.d.keepVisible(rows)},
      'chosen.length'(count){if(!count)this.moreActions=false},
      'item.current'(){
        this.imageState='loading';this.downloadNotice='';
        if(!this.item)this.pause()
      },
      // Each slide gets its full reading time after the image is visible.
      slide(version){
        clearTimeout(this.timer);
        if(version)this.timer=setTimeout(()=>this.step(1),this.slideMs)
      },
      'drive.photoFocus':{immediate:true,handler(id){
        if(id&&!this.previewOnly)this.$nextTick(()=>this.focusPhoto(id))
      }}
    },
    mounted(){
      document.addEventListener('visibilitychange',this.suspend)
    },
    beforeUnmount(){
      this.pause();
      document.removeEventListener('visibilitychange',this.suspend)
    },
    methods:{
      coords,hasGPS,media,isVideo,kindName,
      personName(p){
        return personName(p)+(p&&this.repeatedNames.has(p.name.toLowerCase())?' #'+p.id:'')
      },
      grouped(keys,items=this.photos) {
        const map=new Map();
        for(const n of items){
          for(const key of keys(media(n))||[]){
            if(!map.has(key))map.set(key,[]);
            map.get(key).push(n)
          }
        }
        return map
      },
      cards(items,groups){
        return items.map(item=>{
          const members=groups.get(item.id)||[];
          return {...item,count:members.length,files:members.filter(n=>!n.photo).length,image:byId(members,item.cover)||members[0]}
        })
      },
      date(n){return this.field==='taken'&&n.photo.taken?n.photo.taken.replace('T',' '):this.d.stamp(n.photo.uploaded||n.modified)},
      dateTitle(key){
        const [y,m,d]=key.split('-');
        return y+' 年'+(m?' '+Number(m)+' 月':'')+(d?' '+Number(d)+' 日':'')
      },
      placeName(p){
        const near=this.opts.geo?nearby(p):null;
        if(this.area.field==='place')return p.place||(!hasGPS(p)?'无坐标':'未填写地点');
        if(!hasGPS(p))return p.place?'仅有手动地名':'无位置信息';
        return near?.[this.area.field]||'未匹配附近地名'
      },
      setFrame(lat,lng,scale){
        scale=clip(scale,1,512);
        Object.assign(this.area,{scale,lng:scale===1?0:fold(lng),lat:clip(lat,-90+90/scale,90-90/scale)})
      },
      centerAt(p){
        const a=this.area;
        Object.assign(a,{latitude:+p.lat.toFixed(6),longitude:+p.lng.toFixed(6),radius:true,place:'',inFrame:false});
        this.setFrame(p.lat,p.lng,Math.max(16,a.scale))
      },
      inArea(p) {
        const a=this.area;
        if(a.place && this.placeName(p)!==a.place)return false;
        if(a.inFrame&&(!hasGPS(p)||Math.abs(p.lat-a.lat)>90/a.scale||Math.abs(fold(p.lng-a.lng))>180/a.scale))return false;
        if(a.radius&&(!this.coordinatesOK||!hasGPS(p)||distance(p,{lat:+a.latitude,lng:+a.longitude})>+a.km))return false;
        return true
      },
      resetTime(){Object.assign(this,initialTime())},
      resetArea(){this.area=initialMap()},
      openTab(tab,value=0){
        this.d.unselect();this.year='';this.mediaType='all';this.tab=tab;this.timeOptions=false;this.moreActions=false;
        this.d.activeAlbumId=tab==='albums'?value:0;
        this.personId=tab==='people'?value:0;
        this.scene=tab==='scenes'?value:'';
        this.area=initialMap();
        if(this.$refs.scroller)this.$refs.scroller.scrollTop=0;
        if(this.d.$refs.main)this.d.$refs.main.scrollTop=0
      },
      focusPhoto(id) {
        if(!this.$refs.scroller)return;
        this.openTab('all');
        this.d.photoFocus=0;
        if(!this.photos.some(n=>n.id===id)){this.d.error='该项目已移除，请刷新媒体库';return}
        this.d.selection=[id];
        this.$nextTick(()=>{
          const target=this.$refs.scroller?.querySelector('[data-node="'+Number(id)+'"]');
          target?.focus({preventScroll:true});target?.scrollIntoView({block:'center'})
        })
      },
      toggleGroup(members) {
        const ids=members.map(n=>n.id);
        const chosen=new Set(this.d.selection), all=ids.every(id=>chosen.has(id));
        for (const id of ids) if(all)chosen.delete(id);else chosen.add(id);
        this.d.selection=[...chosen]
      },
      open(mode,form={}){
        if(this.busy)return;
        if(!this.mode){
          this.returnFocus=document.activeElement;
          this.originPhoto=mode==='view'?form.id:0
        }
        if(mode==='editPerson'||mode==='editAlbum')
          Object.assign(form,{startName:form.name,startHidden:form.hidden,startPosition:form.position});
        this.pause();
        this.expanded=false;this.problem='';this.mode=mode;this.form=form;
        this.imageState='loading';this.downloadNotice='';
        this.$nextTick(()=>{if(this.mode)openDriveDialog(this.$refs.box)})
      },
      close(){
        if(this.busy)return;
        this.pause();this.$refs.box?.close();
        this.mode='';this.problem='';this.form={};this.expanded=false;
        const origin=this.returnFocus;
        const target=origin?.isConnected&&origin!==document.body?origin:
          this.originPhoto&&document.querySelector('[data-node="'+Number(this.originPhoto)+'"]');
        if(target)target.focus({preventScroll:true});
        this.returnFocus=null;this.originPhoto=0
      },
      editPhoto(n){
        const p=media(n);
        this.open('meta',{id:n.id,rev:n.rev,current:n.current,taken:p.taken||'',lat:p.lat??'',lng:p.lng??'',place:p.place||'',
          resetLocation:false,resetDate:false})
      },
      manageAlbum(a){
        this.open(a?'editAlbum':'album',a?
          {id:a.id,rev:a.rev,name:a.name,originalName:a.name,cover:a.cover||0,originalCover:a.cover||0,position:this.albums.findIndex(item=>item.id===a.id)}:{name:''})
      },
      // Freeze both sides of a membership edit. Snapshot refreshes, a new
      // search or a slideshow step must not change an outstanding request.
      showAlbumPicker(nodes,from=null){
        if(!nodes.length||nodes.some(n=>!n?.photo||n.trash)){
          this.d.error='请选择媒体库中未移入回收站的照片或视频。';return
        }
        const albums=this.albums.filter(a=>a.id!==from?.id);
        this.open(from?'move':'add',{
          album:albums.length>1?'':albums[0]?.id||0,name:'',items:nodes.slice(),from,albums,
          batch:nodes===this.chosen
        })
      },
      libraryItems(album){
        const available=[],included=[];
        for(const n of this.photos.slice().sort((a,b)=>b.photo.uploaded-a.photo.uploaded||b.id-a.id)){
          (n.photo.albums.includes(album)?included:available).push(n)
        }
        return available.concat(included)
      },
      pickMembers(){
        this.open('pick',{...revision(this.album),name:this.album.name,items:this.libraryItems(this.album.id),
          selected:new Set(),query:'',limit:48,selectedOnly:false})
      },
      remove(){
        this.open('remove',{...revision(this.album),name:this.album.name,items:this.chosen.slice(),batch:true})
      },
      async reviewAlbum(){
        if(this.busy)return;
        this.busy=true;
        try{
          if(!await this.d.refresh())throw Error(this.d.readError);
          const x=this.form, source=x.from?.id||(this.mode==='remove'?x.id:0);
          const items=this.albumItems.map(n=>{
            const current=this.d.map[n.id];
            if(!current?.photo||current.trash||current.current!==n.current||source&&!current.photo.albums.includes(source))
              throw Error('“'+n.name+'”已变化或移出，请关闭后重新选择媒体。');
            return current
          });
          if(x.id){
            const album=this.d.albumById[x.id];
            if(!album)throw Error('相册已删除，请关闭后重新选择相册。');
            Object.assign(x,revision(album),{name:album.name})
          }else{
            if(source&&!this.d.albumById[source])throw Error('来源相册已删除，请关闭后重新选择相册。');
            if(source)x.from=this.d.albumById[source];
            x.albums=this.albums.filter(a=>a.id!==source);
            if(x.album&&!byId(x.albums,x.album))x.album=''
          }
          if(this.mode==='pick'){
            x.items=this.libraryItems(x.id);
            x.selected=new Set(items.filter(n=>!n.photo.albums.includes(x.id)).map(n=>n.id))
          }else x.items=items;
          this.problem='';x.reviewed=true;
          this.$nextTick(()=>openDriveDialog(this.$refs.box))
        }catch(e){this.problem=e.message}
        finally{this.busy=false}
      },
      managePerson(p){
        this.open(p?'editPerson':'person',p?
          {id:p.id,rev:p.rev,name:p.name,originalName:this.personName(p),hidden:p.hidden,cover:p.cover||0,originalCover:p.cover||0}:{name:''})
      },
      confirmMerge(){
        const p=this.form;
        this.open('merge',{id:p.id,rev:p.rev,name:this.personName(byId(this.people,p.id)),merge:0,options:this.people.filter(n=>n.id!==p.id)})
      },
      editFaces(n,face=null){
        this.open('faces',{id:n.id,rev:n.rev,current:n.current,face:face?.id||0,person:face?.person||0,name:'',act:'assign'})
      },
      beginView(n,play=false,hit=null) {
        if(!n)return;
        if(isVideo(n)||!n.photo){
          if(this.mode)this.close();
          this.d.portablePreview(n);
          return
        }
        const ids=this.slides.map(x=>x.id);
        this.open('view',{id:n.id,ids:ids.includes(n.id)?ids:[n.id],hit:hit||this.d.previewHit(n)});
        if(play)this.play()
      },
      suspend(){if(document.hidden){this.pause();this.$refs.live?.pause()}},
      pause(){clearTimeout(this.timer);this.playing=false},
      play(){this.$refs.live?.pause();this.playing=true},
      step(dir) {
        const ids=this.form.ids.filter(id=>{
          const n=this.d.map[id];return n?.photo&&!n.trash&&!isVideo(n)
        });
        this.form.ids=ids;
        if(ids.length<2){this.pause();return}
        this.form.id=ids[(ids.indexOf(this.form.id)+dir+ids.length)%ids.length];
        this.form.hit=this.d.previewHit(this.item)
      },
      key(e){
        if(this.mode!=='view'||!this.item||e.target.tagName==='VIDEO')return;
        if(['ArrowLeft','ArrowRight'].includes(e.key)){e.preventDefault();this.step(e.key==='ArrowLeft'?-1:1)}
      },
      download(kind){
        this.pause();
        this.downloadNotice=kind;
        this.d.feedback('已请求下载'+kind,kind==='实况视频'?this.item.live.name:this.item.name)
      },
      withItem(op) {
        const n=this.item;
        this.close();
        if(op==='bundle')this.d.bundle([n]);
        else this.d.open(op,n)
      },
      payload(){
        const x=this.form, id=x.id, rev=x.rev;
        const album={action:'photoAlbum',id,rev}, person={action:'photoPerson',id,rev};
        if(this.mode==='meta'){
          if(!this.item?.photo||this.item.rev!==x.rev)throw Error('媒体已变化，请关闭后重新核对');
          const p=this.item.photo,v={action:'photoMeta',id,rev};
          if(x.resetDate)v.taken=null;
          else if(x.taken!==(p.taken||''))v.taken=x.taken;
          if(x.resetLocation)v.resetLocation=true;
          else if(x.clearLocation||x.lat!==(p.lat??'')||x.lng!==(p.lng??'')||x.place!==(p.place||'')){
            if((x.lat==='')!==(x.lng===''))throw Error('经纬度需同时填写，或同时留空');
            Object.assign(v,{lat:x.lat===''?null:Number(x.lat),lng:x.lng===''?null:Number(x.lng),place:x.place.trim()})
          }
          return v
        }
        if(albumActions.includes(this.mode)){
          const items=this.albumItems.map(revision);
          if(!items.length||items.length>5000)throw Error('每次请选择 1 至 5000 项媒体。');
          if(this.mode==='remove')return {...album,remove:items};
          if(this.mode==='pick')return {...album,add:items};
          if(x.album==='')throw Error('请选择目标相册。');
          const destination=x.album?revision(byId(x.albums,x.album)):{name:x.name.trim()};
          return {...album,...destination,add:items,from:x.from?revision(x.from):undefined}
        }
        if(this.mode==='deleteAlbum')return {...album,delete:true};
        if(this.mode==='deletePerson')return {...person,delete:true};
        const cover=x.cover===x.originalCover?undefined:(x.cover||null);
        if(this.mode==='editAlbum')return {...album,name:x.name.trim(),cover,position:x.position};
        if(this.mode==='album')return {...album,name:x.name.trim()};
        if(this.mode==='editPerson')return {...person,name:x.name.trim(),cover,hidden:x.hidden};
        if(this.mode==='person')return {...person,name:x.name.trim()};
        if(this.mode==='merge'){
          const from=byId(x.options,x.merge);
          if(!from)throw Error('请选择要合并的人物');
          return {...person,merge:from.id,mergeRev:from.rev}
        }
        if(this.mode==='faces'){
          if(!this.item||this.item.rev!==x.rev)throw Error('媒体已变化，请关闭后重新核对');
          const v={action:'photoFace',id,rev};
          if(x.face)v.face=x.face;
          if(x.act==='delete')v.delete=true;
          else if(x.act==='assign'){
            if(x.person)v.person=x.person;
            else if(x.name.trim())v.name=x.name.trim();
            else throw Error('请选择已有的人物，或填写新人物名称')
          } else v.ignore=x.act==='ignore';
          return v
        }
      },
      async save(){
        if(this.busy||this.readOnly)return;
        this.busy=true;this.problem='';
        try{
          const result=await this.d.run(this.payload(),this.form);
          const msg={album:'已创建相册',person:'已创建人物',
            editAlbum:'已保存相册',editPerson:'已保存人物',deleteAlbum:'已删除相册，原件仍在媒体库',deletePerson:'已删除人物',
            meta:'已保存拍摄信息',faces:'已更新相同内容的人物标记',merge:'已合并人物'}[this.mode];
          if(!this.previewOnly&&['deleteAlbum','deletePerson'].includes(this.mode))this.openTab(this.tab);
          if(this.mode==='album')this.openTab('albums',result.id);
          if(this.form.batch||this.mode==='merge')this.d.unselect();
          if(this.mode==='remove')this.d.feedback('已从“'+this.form.name+'”移除 '+result.removed+' 项','原件仍在媒体库');
          else if(albumActions.includes(this.mode)){
            const name=this.d.albumById[result.id]?.name||byId(this.form.albums||[],result.id)?.name||this.form.name;
            const detail='新增 '+result.added+' 项'+(result.existing?' · 已在相册 '+result.existing+' 项':'');
            const state=this.mode==='move'?'已移动 '+result.removed+' 项到':result.added?'已添加到':'已在相册';
            this.d.feedback(state+'“'+name+'”',detail)
          }else this.d.feedback(msg);
          this.busy=false;this.close()
        }catch(e){
          this.problem=e.message;
          this.form.canReview=albumActions.includes(this.mode)&&!e.unconfirmed&&!this.d.readError;
          this.$nextTick(()=>this.$refs.problem?.scrollIntoView({block:'nearest'}))
        }
        finally{this.busy=false}
      }
    },
    template:`
      <template v-if="!previewOnly">
      <div class="heading photo-heading">
        <h1>媒体空间 <small v-if="!album">{{photos.length}} 项</small></h1>
        <div class="actions">
          <button @click="d.goTrash('photos')" aria-label="媒体空间回收站"><ic n="Trash2"></ic>回收站</button>
          <button @click="d.pickLive(null,album)">添加实况照片</button>
          <button class="primary" @click="d.pickPhotos(album)"><ic n="Upload"></ic>{{album?'上传到本相册':tab==='all'?'上传照片和视频':'上传到媒体库'}}</button>
        </div>
      </div>
      <div class="page-scroll photo-page" ref="scroller">
        <nav class="ph-tabs" aria-label="媒体浏览">
          <button v-for="(title,k) in tabs" :key="k" :aria-pressed="tab===k" @click="openTab(k)">{{title}}</button>
          <button class="ph-search" @click="d.searchPhotos(album?.id||0)"><ic n="Search"></ic>{{album?'搜索本相册':'搜索媒体'}}</button>
        </nav>
        <p v-if="tab!=='all'" class="muted">{{album?'上传或拖入的媒体将保存在媒体库，同时加入本相册。':'上传或拖入的媒体只保存到媒体库。'}}</p>
        <div v-if="!opts.thumbs" class="notice">缩略图已关闭。仍可点开查看原件。</div>
        <template v-if="tab==='albums'">
          <div class="ph-row">
            <button v-if="album" class="link" @click="openTab('albums')"><ic n="ChevronLeft"></ic>所有相册</button>
            <h2 v-else>我的相册</h2>
            <div class="actions">
              <template v-if="album">
                <button class="soft" @click="pickMembers"><ic n="Plus"></ic>从媒体库添加</button>
                <button @click="manageAlbum(album)">编辑相册</button>
              </template>
              <template v-else>
                <button @click="d.photoSmart()">智能相册</button>
                <button class="soft" @click="manageAlbum()"><ic n="Plus"></ic>新建相册</button>
              </template>
            </div>
          </div>
          <template v-if="!album">
            <div v-if="!albums.length" class="ph-empty">
              <ic n="Image"></ic><h2>按自己的方式整理照片和视频</h2>
              <p>先建一个相册，或在媒体库中选中项目后点“添加到相册”。每项可加入多个相册。</p>
            </div>
            <div class="ph-folders">
              <article v-for="a in albumCards" class="ph-folder" :key="a.id">
                <button @click="openTab('albums',a.id)" :aria-label="'打开相册 '+a.name">
                  <span class="ph-cover"><media-thumb :drive="d" :item="a.image"></media-thumb></span>
                  <b>{{a.name}}</b><small>{{a.count}} 项</small>
                </button>
                <button class="icon-btn" @click="manageAlbum(a)" :aria-label="'编辑相册 '+a.name"><ic n="Pencil"></ic></button>
              </article>
            </div>
          </template>
        </template>
        <template v-if="tab==='people'">
          <div class="ph-row">
            <button class="link" v-if="person" @click="openTab('people')"><ic n="ChevronLeft"></ic>所有人物</button>
            <h2 v-else>人物 · 全部空间</h2>
            <div class="actions">
              <label v-if="hasHidden&&!person"><input type="checkbox" v-model="showHidden"> 显示隐藏的人物</label>
              <button v-if="person&&!person.hidden" @click="d.searchPerson(person)"><ic n="Search"></ic>{{repeatedNames.has(person.name.toLowerCase())?'在全部空间搜索同名人物':'在全部空间搜索此人'}}</button>
              <button v-if="person" @click="managePerson(person)">编辑人物</button>
              <button @click="managePerson()" class="soft"><ic n="Plus"></ic>新建人物</button>
            </div>
          </div>
          <p v-if="!person" class="muted">{{opts.faces?'自动分组可能有误。':'人脸识别已关闭。'}}两个空间共用人物。打开照片或视频详情，选择“标记与纠正人物”即可手动调整。</p>
          <template v-else>
            <h2>{{personName(person)}}</h2>
            <p v-if="person.hidden" class="muted">此人物已隐藏。要按此人搜索，请在“编辑人物”里取消隐藏。</p>
            <details class="ph-files" v-if="personFiles.length" :key="person.id" :open="!members.length">
              <summary>文件空间 · {{personFiles.length}} 项</summary>
              <div class="ph-file" v-for="n in personFiles" :key="n.id">
                <button class="ph-cover" :aria-label="'查看'+kindName(n)+' '+n.name" @click="beginView(n)"><media-thumb :drive="d" :item="n"></media-thumb></button>
                <div><strong>{{n.name}}</strong><small>{{kindName(n)}} · {{d.pathOf(n.parent)}}</small></div>
                <div class="actions">
                  <button class="link" @click="editPhoto(n)">{{kindName(n)}}详情</button>
                  <button class="link" @click="editFaces(n)">标记与纠正人物</button>
                  <button class="link" @click="d.locate(n)">打开所在位置</button>
                </div>
              </div>
            </details>
          </template>
          <div v-if="!person" class="actions"><small v-if="analysisNotice">{{analysisNotice}}</small><button class="link" @click="d.goSection('tasks','index')">查看分析任务</button></div>
          <div v-if="!person" class="ph-folders ph-people">
            <article v-for="p in personCards" class="ph-folder" :key="p.id">
              <button @click="openTab('people',p.id)" :aria-label="'查看人物 '+personName(p)">
                <span class="ph-cover"><media-thumb :drive="d" :item="p.image" glyph="User"></media-thumb></span>
                <b>{{personName(p)}}{{p.hidden?' · 已隐藏':''}}</b><small>媒体空间 {{p.count-p.files}} · 文件空间 {{p.files}}</small>
              </button>
              <button class="icon-btn" @click="managePerson(p)" :aria-label="'编辑人物 '+personName(p)"><ic n="Pencil"></ic></button>
            </article>
          </div>
          <div v-if="!person&&!personCards.length" class="ph-empty"><ic n="User"></ic><h2>暂无可显示的人物</h2>
            <button @click="openTab('all')">从媒体库开始标记</button>
          </div>
        </template>
        <template v-if="tab==='scenes'">
          <div class="ph-row">
            <button v-if="scene" class="link" @click="openTab('scenes')"><ic n="ChevronLeft"></ic>所有分类</button>
            <h2 v-else>场景与物体</h2>
            <button @click="d.goSection('tasks','index')">查看分析任务</button>
          </div>
          <p v-if="analysisNotice" class="muted">{{analysisNotice}}</p>
          <div v-if="!sceneCards.length" class="ph-empty"><ic n="Tags"></ic>
            <h2>{{opts.scenes?'暂时没有识别结果':'场景识别已关闭'}}</h2>
            <p>启用本地分析并完成识别后，同一项可以出现在多个分类中。</p>
          </div>
          <div v-if="!scene" class="ph-folders">
            <article v-for="s in sceneCards" :key="s.name" class="ph-folder">
              <button @click="openTab('scenes',s.name)">
                <span class="ph-cover"><media-thumb :drive="d" :item="s.cover" glyph="Tags"></media-thumb></span>
                <b>{{s.name}}</b><small>{{s.count}} 项</small>
              </button>
            </article>
          </div>
        </template>
        <section v-if="tab==='places'" class="card stack pm">
          <div class="ph-row"><h2>拍摄地点</h2><button class="link" @click="resetArea">重置地点筛选</button></div>
          <p v-if="!opts.geo" class="notice">地理分析已关闭，仅显示手动位置。</p>
          <local-map :points="photos" :area="area" @set="setFrame" @choose="centerAt"></local-map>
          <small>离线示意图 · Natural Earth 数据。点击地图放大，点击单个标记查找附近拍摄的照片和视频。地名按 50 km 内最近的数据点推测，可能与实际行政区不同。</small>
          <div class="actions">
            <label><input type="checkbox" v-model="area.inFrame"> 仅看地图范围内</label>
            <label><input type="checkbox" v-model="area.radius"> 按距离查找</label>
          </div>
          <div class="ph-fields" v-if="area.radius">
            <label>中心纬度<input type="number" step="any" min="-90" max="90" v-model="area.latitude"></label>
            <label>中心经度<input type="number" step="any" min="-180" max="180" v-model="area.longitude"></label>
            <label>半径（公里）<input type="number" step="any" min="0" v-model="area.km"></label>
            <button @click="centerAt(area)">用地图中心</button>
          </div>
          <small v-if="area.radius&&!coordinatesOK" class="danger">请填写有效经纬度及大于 0 的半径。</small>
          <div class="actions">
            <select aria-label="地点分组" v-model="area.field" @change="area.place=''">
              <option value="country">国家或地区</option><option value="region">行政区</option><option value="city">城市</option><option value="place">自定义地名</option>
            </select>
            <select aria-label="选择地点" v-model="area.place">
              <option value="">所有地点</option>
              <option v-for="p in placeCards" :key="p.name" :value="p.name">{{p.name}} · {{p.count}} 项</option>
            </select>
          </div>
        </section>
        <template v-if="viewing&&!(person&&personFiles.length&&!members.length)">
          <div class="ph-row ph-controls">
            <h2>{{person?'媒体空间':groupTitle}} <small>{{visible.length}} 项</small></h2>
            <div v-if="!album||members.length" class="actions">
              <select v-model="mediaType" aria-label="媒体类型" @change="year=''">
                <option value="all">所有类型</option><option value="image">照片</option>
                <option value="live">实况照片</option><option value="video">视频</option>
              </select>
              <button v-if="tab==='all'" class="link" @click="d.photoReports()">重复与相似</button>
              <button aria-controls="ph-time-options" :aria-expanded="timeOptions" @click="timeOptions=!timeOptions"><ic n="ArrowUpDown"></ic>时间与排序</button>
              <button v-if="slides.length>1" @click="beginView(slides[0],true)"><ic n="Play"></ic>照片幻灯片</button>
            </div>
          </div>
          <div v-if="!album||members.length" class="actions ph-time">
            <small>{{timeLabel}}</small>
            <button v-if="year" class="link" @click="year=''">查看所有年份</button>
            <template v-if="mediaType!=='all'||year">
              <small>当前筛选显示 {{visible.length}} / {{members.length}} 项</small>
              <button class="link" @click="mediaType='all';year=''">清除类型和年份筛选</button>
            </template>
          </div>
          <div class="ph-fields ph-time-options" id="ph-time-options" v-show="timeOptions&&(!album||members.length)">
              <label>时间来源<select aria-label="时间来源" v-model="field" @change="year=''">
                <option value="taken">按拍摄时间</option><option value="uploaded">按上传时间</option>
              </select></label>
              <label>年份<select aria-label="年份" v-model="year">
                <option v-if="year&&!years.includes(year)" :value="year">{{year}} 年 · 无结果</option>
                <option value="">所有年份</option><option v-for="y in years" :key="y" :value="y">{{y}} 年</option>
              </select></label>
              <label>时间分组<select aria-label="时间分组" v-model="unit">
                <option value="year">按年</option><option value="month">按月</option><option value="day">按日</option>
              </select></label>
              <label>时间顺序<select v-model="oldest"><option :value="false">最新优先</option><option :value="true">最早优先</option></select></label>
              <button class="link" @click="resetTime">重置时间与排序</button>
          </div>
          <div v-if="chosen.length||visible.length" class="actions ph-actions" aria-label="媒体操作">
            <label><input type="checkbox" :checked="allChecked" :indeterminate="!!chosen.length&&!allChecked" @change="toggleGroup(visible)"> 全选当前结果</label>
            <template v-if="chosen.length">
              <strong>已选 {{chosen.length}} 项</strong>
              <button class="link" @click="d.unselect()">取消选择</button>
              <button @click="showAlbumPicker(chosen)">添加到相册</button>
              <button v-if="album" @click="showAlbumPicker(chosen,album)">移动到其他相册</button>
              <button v-if="album" @click="remove">从相册移除</button>
              <button @click="d.bundle()">打包下载</button>
              <button @click="d.shareSelection()">分享链接</button>
              <button :aria-expanded="moreActions" aria-controls="ph-more" @click="moreActions=!moreActions"><ic n="Ellipsis"></ic>更多操作</button>
              <div id="ph-more" class="actions" v-show="moreActions">
                <button v-if="chosen.length===1" @click="editPhoto(chosen[0])">{{kindName(chosen[0])}}详情</button>
                <button v-if="chosen.length===1" @click="editFaces(chosen[0])">标记与纠正人物</button>
                <button @click="d.portableExport(false)">导出文件</button>
                <button @click="d.transfer('copy',chosen)">复制到文件空间</button>
                <button @click="d.transfer('move',chosen)">移动到文件空间</button>
                <button class="danger" @click="d.open('trash')">移入回收站</button>
              </div>
            </template>
            <small v-else>点击查看原件，勾选后可添加到相册或批量整理。</small>
          </div>
          <div v-if="!visible.length" class="ph-empty">
            <ic n="Image"></ic>
            <template v-if="!photos.length&&tab==='all'">
              <h2>开始建立媒体库</h2>
              <p>拖入照片和视频，或从文件空间复制或移动。两个空间共用配额，添加到相册不增加用量。实况照片请用“添加实况照片”配对。</p>
              <button class="primary" @click="d.pickPhotos()"><ic n="Plus"></ic>选择照片和视频</button>
            </template>
            <template v-else-if="album&&!members.length">
              <h2>相册里还没有照片和视频</h2>
              <p>选择“从媒体库添加”，或直接拖入本机文件。一项媒体可以加入多个相册，加入相册不增加配额用量。</p>
            </template>
            <template v-else>
              <h2>当前范围没有匹配的媒体</h2>
              <button @click="openTab('all')">返回媒体库</button>
            </template>
          </div>
          <section v-for="[dateKey,items] in groups" :key="dateKey" class="ph-group">
            <h3><button class="link" @click="toggleGroup(items)" :aria-label="'切换选择 '+dateTitle(dateKey)">
              {{dateTitle(dateKey)}} <small>{{items.length}} 项</small>
            </button></h3>
            <div class="ph-wall">
              <article v-for="n in items" :key="n.id" :class="{'ph-selected':d.selectedIds.has(n.id)}">
                <button class="ph-photo" :data-node="n.id" :aria-label="'查看'+kindName(n)+' '+n.name" @click="beginView(n)">
                  <span class="ph-image">
                    <media-thumb :drive="d" :item="n"></media-thumb>
                    <small v-if="n.live" class="ph-live">实况</small>
                    <small v-else-if="isVideo(n)" class="ph-live"><ic n="Play"></ic>视频 {{n.photo.duration>0?d.mediaTime(n.photo.duration):''}}</small>
                  </span>
                  <b>{{n.name}}</b>
                </button>
                <div class="ph-caption">
                  <label><input type="checkbox" v-model="d.selection" :value="n.id" :aria-label="'选择'+kindName(n)+' '+n.name"></label>
                  <small>{{date(n).slice(5)}} {{field==='taken'&&!n.photo.taken?'上传':''}}</small>
                  <button class="icon-btn" :aria-label="(n.fav?'取消收藏 ':'收藏 ')+n.name" @click="d.favorite(n)">
                    <ic n="Star" :class="{gold:n.fav}"></ic>
                  </button>
                  <button class="icon-btn" :aria-label="kindName(n)+'详情 '+n.name" @click="editPhoto(n)"><ic n="Ellipsis"></ic></button>
                </div>
              </article>
            </div>
          </section>
        </template>
      </div>
      <drive-feedback :drive="d" idle="照片和视频保存在网盘主机" task-links></drive-feedback>
      </template>
      <dialog ref="box" class="ph-dialog" :class="{'ph-preview':mode==='view','ph-expanded':expanded}" aria-labelledby="ph-title"
          @cancel.prevent="close" @keydown="key">
        <form v-if="mode" @submit.prevent="save">
          <div class="line-between">
            <h2 id="ph-title">{{dialogTitle}}</h2>
            <button type="button" class="icon-btn" :disabled="busy" aria-label="关闭媒体面板" @click="close"><ic n="X"></ic></button>
          </div>
          <fieldset class="ph-body" :disabled="busy">
          <template v-if="['view','meta','faces'].includes(mode)&&!item">
            <p class="notice">该项目已变化或不可用，请关闭面板后重新选择。</p>
          </template>
          <template v-else-if="mode==='view'">
            <div class="actions ph-player">
              <button type="button" :disabled="form.ids.length<2" @click="step(-1)"><ic n="ChevronLeft"></ic>上一项</button>
              <span role="status">{{form.ids.indexOf(form.id)+1}} / {{form.ids.length}}</span>
              <button type="button" :disabled="form.ids.length<2" @click="step(1)">下一项<ic n="ChevronRight"></ic></button>
              <button type="button" class="ph-slideshow" :class="{soft:playing}"
                :disabled="form.ids.length<2||imageState==='failed'" @click="playing?pause():play()">
                <ic :n="playing?'Pause':'Play'"></ic>{{playing?'暂停':'幻灯片'}}
                <span v-if="slide" :key="slide" class="ph-countdown" :style="{animationDuration:slideMs+'ms'}" aria-hidden="true"></span>
              </button>
              <button type="button" @click="expanded=!expanded">{{expanded?'退出全屏':'全屏'}}</button>
            </div>
            <search-image preview photo :key="item.current" :hit="hit"
              :src="d.url(item.current,true)" :alt="item.name" @ready="imageState='ready'"
              @error="imageState='failed';pause()" @interact="pause"></search-image>
            <strong>{{item.name}}</strong>
            <div class="actions">
              <button type="button" @click="editPhoto(item)">照片详情</button>
              <button type="button" v-if="item.photo" @click="showAlbumPicker([item])">添加到相册</button>
              <button type="button" @click="pause();d.openVisual(item)">用此图搜索</button>
              <a class="btn" :href="d.url(item.current)" download @click="download('原图')">下载原图</a>
              <button type="button" @click="editFaces(item)">标记与纠正人物</button>
              <small v-if="downloadNotice==='原图'" role="status">已请求下载原图，请在浏览器中查看。</small>
            </div>
          </template>
          <template v-else-if="mode==='meta'">
            <div class="ph-info">
              <button type="button" class="ph-cover" :aria-label="'查看'+original" :disabled="busy||metaChanged" @click="beginView(item)">
                <media-thumb :drive="d" :item="item"></media-thumb>
                <small v-if="info.video" class="ph-live"><ic n="Play"></ic>{{info.duration>0?d.mediaTime(info.duration):'视频'}}</small>
              </button>
              <div>
                <strong>{{item.name}}</strong>
                <p>{{d.spaceNames[item.space]}}<template v-if="!item.photo"> · {{d.pathOf(item.parent)}}</template></p>
                <p>{{item.photo?'上传于':'修改于'}} {{d.stamp(info.uploaded||item.modified)}} · {{d.bytes(item.size)}}</p>
                <p v-if="info.camera">{{info.camera}}</p>
                <p v-if="info.width&&info.height">{{info.width}} × {{info.height}}</p>
                <p v-if="!item.photo&&info.taken">拍摄时间 · {{info.taken.replace('T',' ')}}</p>
                <p v-if="!item.photo&&hasGPS(info)">地点 · {{coords(info)}} · {{placeName(info)}}</p>
                <p v-if="info.albums?.length">相册 · {{albums.filter(a=>info.albums.includes(a.id)).map(a=>a.name).join('、')}}</p>
                <p v-if="info.people.length">人物 · {{people.filter(p=>info.people.includes(p.id)).map(personName).join('、')}}</p>
                <p v-if="info.scenes.length">识别 · {{info.scenes.join('、')}}</p>
              </div>
            </div>
            <div class="actions">
              <button type="button" v-if="item.photo" :disabled="busy||metaChanged" @click="showAlbumPicker([item])">添加到相册</button>
              <button type="button" :disabled="busy||metaChanged" @click="withItem('description')">{{item.description?'编辑描述':'添加描述'}}</button>
              <button type="button" :disabled="busy||metaChanged" @click="withItem('tags')">{{item.tags?'编辑标签':'添加标签'}}</button>
              <button type="button" :disabled="busy||metaChanged" @click="editFaces(item)">标记与纠正人物</button>
              <a class="btn" :href="d.url(item.current)" download @click="download(original)">下载{{original}}</a>
              <small v-if="downloadNotice===original" role="status">已请求下载{{original}}，请在浏览器中查看。</small>
            </div>
            <details>
              <summary>媒体索引</summary>
              <p v-for="entry in d.mediaStatuses(item)" :key="entry.name" :class="{error:entry.error}">{{entry.name}} · {{entry.status}} {{entry.error}}</p>
              <small v-if="info.video">按间隔分析视频画面，短暂出现的人物和文字可能未被采到。</small>
            </details>
            <p v-if="item.description">{{item.description}}</p>
            <p v-if="item.tags">标签 · {{item.tags}}</p>
            <template v-if="item.photo">
            <small v-if="metaChanged" role="status">拍摄信息尚未保存，请先保存或取消再打开其他面板。</small>
            <label>拍摄时间<input v-model="form.taken" type="datetime-local" :disabled="form.resetDate"></label>
            <small>{{info.takenManual?'手动设置':info.taken?'来自原件':'时间线按上传时间展示'}}</small>
            <label><input type="checkbox" v-model="form.resetDate"> 恢复原件拍摄时间</label>
            <label>地点名称<input type="text" maxlength="250" v-model="form.place" :disabled="form.resetLocation"></label>
            <div class="ph-fields">
              <label>纬度<input type="number" step="any" min="-90" max="90" v-model="form.lat" :disabled="form.resetLocation"></label>
              <label>经度<input type="number" step="any" min="-180" max="180" v-model="form.lng" :disabled="form.resetLocation"></label>
            </div>
            <small v-if="info.locationManual">手动设置的位置</small>
            <small v-if="opts.geo&&hasGPS(info)">附近地名 · {{placeName(info)}}</small>
            <div class="actions">
              <button type="button" class="link danger" @click="form.lat='';form.lng='';form.place='';form.clearLocation=true;form.resetLocation=false">移除位置</button>
              <label><input type="checkbox" v-model="form.resetLocation"> 恢复原件位置</label>
            </div>
            <p v-if="form.clearLocation&&!form.resetLocation&&form.lat===''&&!form.place" class="notice">保存后媒体库将不再使用此位置。</p>
            <small>拍摄时间和位置的修正只影响当前条目。原件下载或分享仍可能包含原始 GPS 信息。</small>
            </template>
          </template>
          <template v-else-if="mode==='faces'">
            <div>
              <strong>{{item.name}}</strong> · {{d.spaceNames[item.space]}}
              <p class="muted">人物标记适用于本账号两个空间中的相同内容。<template v-if="copies>1">当前共 {{copies}} 项。</template></p>
            </div>
            <review-video v-if="info.video" ref="live" :key="item.current" :src="d.url(item.current,true)" :face="activeFace"></review-video>
            <fieldset class="ph-body" :disabled="faceChanged">
            <portrait v-if="!info.video" :key="item.current" :item="item" :src="d.url(item.current,true)" :selected="form.face"
              @select="editFaces(item,$event)"></portrait>
            <div class="actions">
              <button type="button" v-for="(face,i) in info.faces" :key="face.id" :class="{soft:form.face===face.id}"
                @click="editFaces(item,face)">{{i+1}} · {{face.ignored?'已忽略':personName(d.personById[face.person])}} · {{face.manual?'手动':'自动'}}<template v-if="info.video&&face.box?.length"> · {{d.mediaTime(face.time,true)}}</template></button>
              <button type="button" :class="{soft:!form.face}" @click="editFaces(item)">新增人物标记</button>
            </div>
            </fieldset>
            <template v-if="activeFace">
              <p>正在修改第 {{info.faces.indexOf(activeFace)+1}} 个标记。选择“新人物”可将此人从原分组拆出。</p>
              <button v-if="activePerson" type="button" class="link" :disabled="faceChanged" @click="managePerson(activePerson)">编辑人物 {{personName(activePerson)}}</button>
              <label>处理方式
                <select v-model="form.act">
                  <option value="assign">指定或更换人物</option>
                  <option v-if="activeFace.ignored&&activeFace.person" value="restore">撤销忽略</option>
                  <option v-if="!activeFace.ignored" value="ignore">忽略这张人脸</option>
                  <option v-if="!activeFace.box?.length" value="delete">移除手动标记</option>
                </select>
              </label>
            </template>
            <template v-if="form.act==='assign'">
              <label>指定人物<select v-model.number="form.person">
                <option :value="0">新人物</option>
                <option v-for="p in people" :key="p.id" :value="p.id">{{personName(p)}}{{p.hidden?' · 已隐藏':''}}</option>
              </select></label>
              <label v-if="!form.person">新人物名称<input required maxlength="80" v-model="form.name"></label>
            </template>
            <p v-if="form.act==='delete'" class="notice">保存后会移除这个手动标记，人物与原件都会保留。</p>
            <small v-if="info.video&&!activeFace">新增标记适用于整段视频。</small>
            <button v-if="faceChanged" type="button" class="link" @click="editFaces(item,activeFace)">放弃本次标记修改</button>
          </template>
          <template v-else-if="mode==='pick'">
            <p>添加到“{{form.name}}”。原件仍在媒体库，不增加配额用量。</p>
            <p v-if="!form.items.length" class="notice">媒体库还是空的。关闭后，选择“上传到本相册”即可添加照片和视频。</p>
            <template v-else>
              <label>按文件名搜索<input type="search" :placeholder="form.selectedOnly?'在已选项目中搜索':'在媒体库中查找照片和视频'" autofocus v-model="form.query" @input="form.limit=48" @keydown.enter.prevent></label>
              <div class="actions">
                <strong role="status">已选 {{form.selected.size}} 项</strong>
                <button type="button" class="link" @click="form.selectedOnly=!form.selectedOnly;form.query='';form.limit=48">{{form.selectedOnly?'显示全部':'查看已选'}}</button>
                <small>匹配 {{pickerMatches.length}} 项</small>
              </div>
              <div class="ph-picker" v-if="pickerMatches.length">
                <label v-for="n in pickerMatches.slice(0,form.limit)" :key="n.id" :class="{'ph-picked':form.selected.has(n.id)}">
                  <span class="ph-image">
                    <media-thumb :drive="d" :item="n"></media-thumb>
                    <small v-if="n.live||isVideo(n)" class="ph-live">{{n.live?'实况':'视频'}}</small>
                  </span>
                  <span class="ph-check">
                    <input type="checkbox" v-model="form.selected" :value="n.id" :aria-label="'选择'+kindName(n)+' '+n.name"
                      :disabled="n.photo.albums.includes(form.id)||form.selected.size>=5000&&!form.selected.has(n.id)">
                    <span>{{n.name}}</span>
                  </span>
                  <small>{{n.photo.albums.includes(form.id)?'已在相册':d.stamp(n.photo.uploaded||n.modified)}}</small>
                </label>
              </div>
              <p v-else class="muted">{{form.selectedOnly&&!form.selected.size?'尚未选择媒体。':'没有匹配的文件。'}}</p>
              <button v-if="pickerMatches.length>form.limit" type="button" @click="form.limit+=48">显示更多</button>
              <small v-if="form.selected.size>=5000">已选满 5000 项，请分批添加。</small>
            </template>
          </template>
          <template v-else-if="mode==='add'||mode==='move'">
            <p v-if="form.from">将 {{form.items.length}} 项加入目标相册，同时从“{{form.from.name}}”移除。媒体库原件和其他相册不受影响。</p>
            <p v-else>添加 {{form.items.length}} 项。原件仍在媒体库，不增加配额用量。</p>
            <strong v-if="form.items.length===1">{{form.items[0].name}}</strong>
            <label>目标相册<select v-model.number="form.album" required autofocus>
              <option disabled value="">请选择相册</option>
              <option v-for="a in form.albums" :key="a.id" :value="a.id">{{a.name}}</option>
              <option :value="0">新建相册</option>
            </select></label>
            <label v-if="form.album===0">相册名称<input required v-model="form.name" maxlength="80"></label>
            <p v-if="alreadyInTarget" class="notice">目标相册已有 {{alreadyInTarget}} 项，不会重复添加。<template v-if="form.from">这些项目也会从来源相册移除。</template></p>
          </template>
          <template v-else-if="mode==='remove'">
            <p>从“{{form.name}}”移除 {{form.items.length}} 项，媒体库原件和其他相册不受影响。</p>
          </template>
          <template v-else-if="mode==='merge'">
            <p>将两个空间内的所选人物并入“{{form.name}}”，合并后只保留目标人物及其名称。此操作不能直接撤销。</p>
            <label>要合并的人物<select v-model.number="form.merge" required>
              <option disabled :value="0">请选择</option>
              <option v-for="p in form.options" :key="p.id" :value="p.id">{{personName(p)}}</option>
            </select></label>
          </template>
          <p v-else-if="mode==='deleteAlbum'">删除相册“{{form.name}}”以及与媒体的关联。所有原件均保留，恢复回收站内的项目也不会重新创建此相册。</p>
          <p v-else-if="mode==='deletePerson'">删除人物“{{form.name}}”会移除两个空间内该人物的手动标记并忽略关联的自动人脸。所有原件仍然保留。</p>
          <template v-else-if="['album','editAlbum','person','editPerson'].includes(mode)">
            <label>{{mode==='album'||mode==='editAlbum'?'相册名称':'人物名称'}}
              <input v-model="form.name" maxlength="80" required autofocus>
            </label>
            <template v-if="form.id">
              <small v-if="mode==='editPerson'">修改适用于两个空间。隐藏后，此人物不参与搜索。</small>
              <label>封面<select aria-label="封面" v-model.number="form.cover">
                <option :value="0">自动选择</option>
                <option v-if="form.originalCover&&!coverChoices.some(n=>n.id===form.originalCover)" :value="form.originalCover">原封面暂不可用</option>
                <option v-for="n in coverChoices" :key="n.id" :value="n.id">{{n.name}} · {{d.spaceNames[n.space]}} · {{d.stamp(media(n).uploaded||n.modified)}} · #{{n.id}}</option>
              </select></label>
              <label v-if="mode==='editAlbum'">相册顺序<select v-model.number="form.position">
                <option v-for="(a,i) in albums" :key="a.id" :value="i">第 {{i+1}} 位</option>
              </select></label>
              <label v-else><input type="checkbox" v-model="form.hidden"> 隐藏人物</label>
              <small v-if="groupChanged" role="status">有未保存的修改，请先保存或取消。</small>
              <fieldset class="actions" :disabled="groupChanged">
                <button type="button" v-if="mode==='editPerson'&&people.length>1" @click="confirmMerge">合并人物</button>
                <button type="button" class="link danger" v-if="mode==='editAlbum'" @click="open('deleteAlbum',{id:form.id,rev:form.rev,name:form.originalName})">删除相册</button>
                <button type="button" class="link danger" v-else @click="open('deletePerson',{id:form.id,rev:form.rev,name:form.originalName})">删除人物</button>
              </fieldset>
            </template>
          </template>
          <template v-if="item?.live&&['view','meta'].includes(mode)">
            <h3>实况照片 · {{item.live.name}}</h3>
            <review-video ref="live" :live="true" :key="item.live.version" :src="d.url(item.live.version,true)" @play="pause"></review-video>
            <div class="actions">
              <a class="btn" :href="d.url(item.live.version)" download @click="download('实况视频')">下载实况视频 · {{d.bytes(item.live.size)}}</a>
              <button type="button" :disabled="busy||metaChanged" @click="withItem('bundle')">打包原图和视频</button>
              <small v-if="downloadNotice==='实况视频'" role="status">已请求下载实况视频，请在浏览器中查看。</small>
            </div>
          </template>
          </fieldset>
          <p v-if="problem" class="error" role="alert" ref="problem">{{problem}}
            <button type="button" v-if="form.canReview" :disabled="busy" @click="reviewAlbum">重新核对</button>
          </p>
          <p v-else-if="form.reviewed" role="status">已更新相册和所选项目，请核对后再提交。</p>
          <footer>
            <strong class="ph-basket" v-if="mode==='pick'">已选 {{form.selected.size}} 项</strong>
            <button type="button" :disabled="busy" @click="close">{{readOnly?'关闭':'取消'}}</button>
            <button v-if="!readOnly&&(!['meta','faces'].includes(mode)||item)" type="submit" class="btn" :class="risky?'danger':'primary'" :disabled="busy||mode==='pick'&&!form.selected.size">{{busy?'提交中…':formButton}}</button>
          </footer>
        </form>
      </dialog>
    `
  };
})();
