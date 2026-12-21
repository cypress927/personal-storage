'use strict';
(() => {
  const modes={
    auto:['综合匹配','优先找相同画面，再找相似画面和内容。'],
    same:['相同画面','用截图找原视频或原图，允许缩放和压缩。'],
    similar:['相似画面','按画面的结构、明暗和颜色查找。'],
    content:['相似内容','用语义搜索查找相近的主体或场景。']
  };
  const unavailable='以图搜图已关闭。可在管理员 → 媒体索引 → 以图搜图开启。';
  const NO_IMAGE='图片无法读取，请改用浏览器支持的静态图片。';
  const whole=()=>({left:0,top:0,right:100,bottom:100});
  const canvas=(width,height)=>{
    const c=document.createElement('canvas');
    c.width=Math.max(1,Math.round(width));
    c.height=Math.max(1,Math.round(height));
    return c
  };
  // Keep an oriented, bounded copy for re-cropping. A video is copied at
  // click time, before another frame can be presented behind the dialog.
  function capture(image,w,h){
    if(!w||!h)throw Error(NO_IMAGE);
    const scale=Math.min(1,1600/Math.max(w,h));
    const c=canvas(w*scale,h*scale),ctx=c.getContext('2d');
    ctx.fillStyle='white';
    ctx.fillRect(0,0,c.width,c.height);
    ctx.drawImage(image,0,0,c.width,c.height);
    return c
  }
  async function readImage(src,signal){
    const image=new Image();
    const local=src instanceof Blob;
    if(local&&src.size>64*1024*1024)throw Error('图片超过 64 MiB，请先缩小或截取需要的区域。');
    const stop=()=>image.removeAttribute('src');
    const srcURL=local?URL.createObjectURL(src):src;
    image.src=srcURL;
    signal.addEventListener('abort',stop);
    try{
      await image.decode();
      return capture(image,image.naturalWidth,image.naturalHeight)
    }catch{throw Error(NO_IMAGE)}
    finally{
      signal.removeEventListener('abort',stop);
      if(local)URL.revokeObjectURL(srcURL);
      stop()
    }
  }
  function cropImage(source,rect){
    const [x,y,w,h]=[rect.left,rect.top,rect.right-rect.left,rect.bottom-rect.top]
      .map((n,i)=>n*(i%2?source.height:source.width)/100);
    const c=canvas(w,h);
    c.getContext('2d').drawImage(source,x,y,w,h,0,0,c.width,c.height);
    return new Promise((resolve,reject)=>c.toBlob(blob=>{
      if(blob&&blob.size<=4*1024*1024)resolve(blob);
      else reject(Error('无法生成搜索图片，请缩小选区后重试。'))
    },'image/jpeg',.95))
  }

  // This query belongs only to the current results page. Neither the
  // original nor the thumbnail belongs in a saved view or history.state.
  window.VisualMixin={
    data:()=>({visualQuery:null,visualRun:null,visualInfo:null,visualScores:{}}),
    computed:{
      visualLabel(){return this.visualQuery&&modes[this.visualQuery.mode][0]}
    },
    methods:{
      openVisual(source){this.$refs.visualPicker.open(source)},
      pasteVisual(e){
        if(![...e.clipboardData.files].some(f=>f.type.startsWith('image/')))return;
        e.preventDefault();
        this.openVisual(e.clipboardData.files)
      },
      releaseVisual(){
        this.visualRun?.controller.abort();
        this.visualRun=null;this.visualInfo=null;this.visualScores={};
        if(this.visualQuery){
          URL.revokeObjectURL(this.visualQuery.url);
          this.sortBy=this.visualQuery.sort;
          this.ascending=this.visualQuery.ascending;
          this.visualQuery=null
        }
      },
      closeVisualOrigin(){
        // Leave the underlying picture or video open on Cancel.
        if(this.mode==='more')this.close();
        if(this.$refs.portable?.mode==='preview')this.$refs.portable.close();
        const gallery=this.$refs.photos||this.$refs.photoPreview;
        if(gallery?.mode==='view')gallery.close()
      },
      applyVisual(source,crop,mode,blob){
        this.closeVisualOrigin();
        this.releaseVisual();
        this.visualQuery=Vue.markRaw({id:uid(),source,crop,mode,blob,url:URL.createObjectURL(blob),
          sort:this.sortBy,ascending:this.ascending});
        this.sortBy='relevance';this.ascending=false;
        this.searchChange();
        this.$nextTick(()=>this.$refs.visualChip?.focus({preventScroll:true}))
      },
      removeVisual(){
        this.releaseVisual();
        if(!this.query.trim()&&!this.filter&&!this.explicitSearch)this.resetSearch();
        this.$refs.search?.focus()
      },
      // Extra keywords and filters operate on the same response. Never
      // re-upload a screenshot for each keystroke or switch of space.
      visualMatches(){
        const q=this.visualQuery,trash=this.lifeScope!=='active';
        if(!this.s.photoSettings.visual)throw Error(unavailable);
        const key=JSON.stringify([q.id,trash,this.s.photoSettings.epoch,this.s.background.rev,
          this.s.nodes.filter(f=>trash||!f.trash).map(f=>(f.photo||f.media)?.source).filter(Boolean)]);
        if(this.visualRun?.key===key)return this.visualRun.promise;
        this.visualRun?.controller.abort();
        const controller=new AbortController();
        const promise=request('/api/visual?mode='+q.mode+'&trash='+trash,q.blob,false,controller.signal)
          .catch(error=>{
            if(this.visualRun?.controller===controller)this.visualRun=null;
            throw error
          });
        this.visualRun=Vue.markRaw({key,controller,promise});
        return promise
      },
      showVisualThumb(f){
        return !!this.visualQuery&&!f.trash&&this.s.photoSettings.thumbs&&(!(f.media||f.photo)?.video||this.s.mediaTools.video)
      },
      visualSummary(hit){return modes[hit.kind][0]+' · 匹配度 '+hit.score.toFixed(3)}
    },
    beforeUnmount(){this.releaseVisual()}
  };

  const empty=()=>({active:false,source:null,crop:whole(),mode:'auto',filter:'',limit:50,pickExisting:false,
    status:'',problem:'',anchor:null,controller:null,failedInput:null});
  window.VisualPicker={
    props:{drive:Object},
    data:()=>({...empty(),modes,unavailable}),
    computed:{
      enabled(){return this.drive.s.photoSettings.visual},
      semantic(){return this.drive.s.photoSettings.semantic},
      pictures(){
        const term=this.filter.trim().toLowerCase();
        return this.drive.s.nodes.filter(n=>!n.trash&&this.drive.kind(n)==='image'&&n.name.toLowerCase().includes(term))
      },
      valid(){
        const {left,top,right,bottom}=this.crop;
        return [left,top,right,bottom].every(n=>Number.isFinite(n)&&n>=0&&n<=100)&&right>left&&bottom>top
      },
      cropped(){const {left,top,right,bottom}=this.crop;return left||top||right!==100||bottom!==100},
      region(){
        const {left,top,right,bottom}=this.crop;
        return {left:left+'%',top:top+'%',width:right-left+'%',height:bottom-top+'%'}
      }
    },
    watch:{pickExisting(value){if(!value)this.$nextTick(()=>this.paint())},filter(){this.limit=50}},
    methods:{
      open(input){
        this.reset();
        this.active=true;
        const previous=this.drive.visualQuery;
        if(previous&&!input){
          this.source=previous.source;this.crop={...previous.crop};this.mode=previous.mode
        }
        if(this.enabled&&input)this.read(input);
        this.$nextTick(()=>{
          if(!this.active)return;
          openDriveDialog(this.$refs.box,this.$refs.choose);
          this.paint()
        })
      },
      reset(){
        this.controller?.abort();
        Object.assign(this,empty())
      },
      close(){
        this.$refs.box.close();
        this.reset()
      },
      paint(){
        const c=this.$refs.canvas,image=this.source;
        if(!image||!c)return;
        c.width=image.width;c.height=image.height;
        c.getContext('2d').drawImage(image,0,0)
      },
      async read(input){
        if(!this.enabled||!input||this.status)return;
        const controller=Vue.markRaw(new AbortController());
        this.controller=controller;
        this.problem='';this.failedInput=null;this.status='正在读取图片…';
        this.pickExisting=false;
        try{
          let image;
          if(input instanceof HTMLVideoElement){
            input.pause();
            if(input.readyState<2||input.seeking)throw Error('当前画面尚未就绪。请返回视频，暂停在需要的画面后重试。');
            image=capture(input,input.videoWidth,input.videoHeight)
          }else if(input instanceof Blob){
            image=await readImage(input,controller.signal)
          }else if(input instanceof FileList){
            if(input.length!==1)throw Error('请一次选择一张图片。');
            image=await readImage(input[0],controller.signal)
          }else{
            const item=this.drive.map[input.id];
            if(item?.trash||item?.current!==input.current)throw Error('原图已变化，请重新选择。');
            image=await readImage(this.drive.url(item.current,true),controller.signal)
          }
          if(controller.signal.aborted)return;
          this.source=image;this.crop=whole();
          this.$nextTick(()=>this.paint())
        }catch(e){
          if(!controller.signal.aborted){this.problem=e.message;this.failedInput=input instanceof FileList?input[0]:input}
        }finally{if(!controller.signal.aborted)this.status=''}
      },
      paste(e){
        if(!e.clipboardData.files.length)return;
        e.preventDefault();
        this.read(e.clipboardData.files)
      },
      point(e){
        const r=e.currentTarget.getBoundingClientRect();
        const percent=x=>Math.min(100,Math.max(0,Math.round(x*1000)/10));
        return [percent((e.clientX-r.left)/r.width),percent((e.clientY-r.top)/r.height)]
      },
      begin(e){
        if(!e.isPrimary||e.button!==0||this.status)return;
        e.currentTarget.setPointerCapture(e.pointerId);
        this.anchor=this.point(e)
      },
      move(e){
        if(!this.anchor||!e.isPrimary)return;
        const [a,b]=this.anchor,[x,y]=this.point(e);
        if(Math.abs(x-a)<1||Math.abs(y-b)<1)return;
        this.crop={left:Math.min(a,x),top:Math.min(b,y),right:Math.max(a,x),bottom:Math.max(b,y)}
      },
      resetCrop(){this.crop=whole()},
      async submit(){
        if(!this.enabled||!this.source||!this.valid||this.status||this.mode==='content'&&!this.semantic)return;
        const {source,crop,mode}=this;
        this.status='正在准备搜索…';this.problem='';
        const controller=Vue.markRaw(new AbortController());
        this.controller=controller;
        try{
          const blob=await cropImage(source,crop);
          if(controller.signal.aborted)return;
          this.close();
          this.drive.applyVisual(source,{...crop},mode,blob)
        }catch(e){if(!controller.signal.aborted){this.status='';this.problem=e.message}}
      }
    },
    beforeUnmount(){this.reset()},
    template: `<dialog ref="box" class="visual-picker" @cancel.prevent="close" @paste="paste"
      @drop.stop.prevent="read($event.dataTransfer.files)" @dragover.stop.prevent aria-labelledby="visual-title">
      <form v-if="active" @submit.prevent="submit">
        <div class="line-between"><h2 id="visual-title">以图搜图</h2>
          <button type="button" class="icon-btn" aria-label="关闭以图搜图" @click="close"><ic n="X"></ic></button>
        </div>
        <template v-if="enabled">
          <small>{{drive.searchHint}}，可在结果页更改范围。</small>
          <div class="actions">
            <button type="button" ref="choose" :disabled="!!status" @click="$refs.input.value='';$refs.input.click()">
              <ic n="Image"></ic>{{source?'更换图片':'选择图片'}}
            </button>
            <input hidden ref="input" type="file" accept="image/*" @change="read($event.target.files)">
            <button type="button" :disabled="!!status" :class="{soft:pickExisting}" :aria-expanded="pickExisting"
              @click="pickExisting=!pickExisting">网盘图片</button>
            <small>也可以粘贴或拖入截图</small>
          </div>
          <div v-if="pickExisting" class="visual-existing stack">
            <input v-model="filter" type="search" placeholder="按文件名查找" aria-label="筛选网盘图片">
            <small v-if="!pictures.length">没有可用图片</small>
            <button type="button" v-for="f in pictures.slice(0,limit)" :key="f.id" @click="read(f)">
              <span>{{f.name}}</span><small>{{drive.pathOf(f.parent)}} · {{drive.stamp(f.modified)}} · {{drive.bytes(f.size)}}</small>
            </button>
            <button v-if="pictures.length>limit" type="button" class="link" @click="limit+=50">显示更多 · 还剩 {{pictures.length-limit}} 项</button>
          </div>
          <div v-else-if="!source" class="visual-empty">
            <ic n="Image"></ic><strong>用截图找原视频或图片</strong>
            <small>可以框选画面，去掉黑边或播放器控件。</small>
          </div>
          <template v-else>
            <div class="visual-stage"><div class="visual-frame" :aria-label="cropped?'已框选画面':'使用整张图'"
              @pointerdown="begin" @pointermove="move" @lostpointercapture="anchor=null">
              <canvas ref="canvas" aria-label="搜索图片预览"></canvas>
              <div v-if="valid&&cropped" class="visual-region" :style="region"></div>
            </div></div>
            <div class="line-between">
              <small>在图中拖动框选要搜索的区域</small>
              <button type="button" class="link" @click="resetCrop" :disabled="!cropped">使用整张图</button>
            </div>
            <details class="visual-adjust">
              <summary>精确调整选区（百分比）</summary>
              <div>
                <label v-for="(name,k) in {left:'左边界',top:'上边界',right:'右边界',bottom:'下边界'}" :key="k">
                  {{name}}<input type="number" v-model.number="crop[k]" step="any" min="0" max="100" required>
                </label>
              </div>
            </details>
            <small v-if="!valid" class="danger">请在 0 至 100 之间设置边界。左边界应小于右边界，上边界应小于下边界。</small>
          </template>
          <label>匹配方式
            <select aria-label="匹配方式" v-model="mode">
              <option v-for="([label],key) in modes" :key="key" :value="key" :disabled="key==='content'&&!semantic">{{label}}</option>
            </select>
            <small>{{modes[mode][1]}}</small>
          </label>
          <small v-if="!semantic&&['auto','content'].includes(mode)">仅匹配画面。查找相似内容需在管理员 → 媒体索引开启语义搜索。</small>
          <small>选区仅发到当前网盘搜索，不占配额，不保存记录。退出搜索即释放。</small>
          <small v-if="drive.query.trim()||drive.filter">结果会同时满足当前关键词和筛选条件。</small>
        </template>
        <p v-else class="notice">{{unavailable}}</p>
        <div v-if="status" class="actions" role="status"><span class="wait-icon" aria-hidden="true"></span>{{status}}</div>
        <div v-if="problem" class="error" role="alert">{{problem}}
          <button type="button" class="link" v-if="failedInput" @click="read(failedInput)">重试读取</button>
        </div>
        <footer>
          <button type="button" @click="close">取消</button>
          <button v-if="enabled" type="submit" class="primary" :disabled="!source||!valid||!!status||pickExisting||(mode==='content'&&!semantic)">开始搜索</button>
          <button v-else-if="drive.user.admin" type="button" class="primary" @click="close();drive.closeVisualOrigin();drive.openSetting({section:'媒体索引',title:'以图搜图'})">前往媒体索引</button>
        </footer>
      </form>
    </dialog>`
  };
})();
