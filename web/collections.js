(() => {
  'use strict';
  const now = () => Math.floor(Date.now()/1000);
  const versionOptions = (d,id) => d.s.versions.filter(v => v.node===id);
  const linkTitle = r => r.files.length>1 ? r.name+' 等 '+r.files.length+' 个文件' : r.name;
  const totalSize = files => files.reduce((n,file)=>n+file.size,0);
  const linkStates = {all:'全部',active:'分享中',paused:'已暂停',expired:'已过期'};
  const props = {drive:{type:Object,required:true}};

  // These are temporary views of the same revisioned file/link records.
  window.CollectionsMixin = {
    data:()=>({collectionDialog:null, shareTime:now(), shareTicker:null}),
    mounted(){
      if(!this.publicToken)this.shareTicker=setInterval(()=>{this.shareTime=now()},30000);
    },
    beforeUnmount(){clearInterval(this.shareTicker)},
    computed:{
      shareList(){
        const grouped = new Map();
        for(const e of this.s.collections?.entries||[]){
          if(!grouped.has(e.share))grouped.set(e.share,[]);
          grouped.get(e.share).push(e)
        }
        return (this.s.shares||[]).map(r=>{
          const files=grouped.get(r.id)||[];
          const left=r.expires-Math.max(this.shareTime,this.clock);
          return {...r,files,bytes:totalSize(files),state:left<=0?'expired':r.paused?'paused':'active',
            expired:left<=0,due:this.prefs.shareReminders!==false&&left>0&&left<=3*86400,
            lan:!!this.s.lan&&this.s.lanShares?.includes(r.id)}
        })
      },
      shareDueCount(){return this.shareList.filter(r=>r.due).length}
    },
    methods:{
      linkCount(items){
        const nodes=new Set(items.flatMap(f=>this.subtree(f).map(n=>n.id)));
        return this.shareList.filter(r=>!r.expired&&r.files.some(n=>nodes.has(n.node))).length
      },
      showVersions(f=this.selected){
        if(!f||f.trash||f.folder)return;
        if(this.mode)this.close();
        this.collectionDialog={screen:'timeline',id:f.id}
      },
      shareSelection(items=this.pickedRows,version=null){
        if(!Array.isArray(items))items=items?.id?[items]:this.pickedRows;
        if(!items.length||items.some(f=>!f||f.folder||f.trash)) {
          this.error='请选择要分享的文件。文件夹请先打开，再选择其中的文件。';return
        }
        if(items.length>1000){this.error='一个分享链接最多包含 1000 个文件。';return}
        if(this.mode)this.close();
        this.collectionDialog={
          screen:'share',days:this.s.settings.shareDays,code:'',origin:this.collectionDialog?.screen==='timeline'?this.collectionDialog:null,
          items:items.map(f=>({id:f.id,name:f.name,rev:f.rev,version:version||f.current}))
        }
      },
      reviewRevocation(links) {
        if(links.length)this.collectionDialog={screen:'revoke',links:links.slice(),
          origin:this.collectionDialog?.screen==='timeline'?this.collectionDialog:null}
      }
    }
  };

  // LCS is computed on line numbers only. The text stays in the browser.
  function compareLines(a,b) {
    const x=a.split('\n'),y=b.split('\n');
    if(x.length+y.length>6000||x.length*y.length>4000000)
      throw new Error('行数超过对比上限，请下载版本后比较。');
    const width=y.length+1;
    const lengths=new Uint16Array((x.length+1)*width);
    for(let i=x.length-1;i>=0;i--){
      const row=i*width;
      for(let j=y.length-1;j>=0;j--){
        const k=row+j;
        lengths[k]=x[i]===y[j]?lengths[k+width+1]+1:Math.max(lengths[k+1],lengths[k+width])
      }
    }
    let left=0,right=0,added=0,removed=0;
    const rows=[];
    while(left<x.length||right<y.length){
      const k=left*width+right;
      if(left<x.length&&right<y.length&&x[left]===y[right]){
        rows.push({left:left+1,right:right+1,sign:' ',text:x[left]});left++;right++;
      }else if(right===y.length||left<x.length&&lengths[k+width]>=lengths[k+1]){
        rows.push({left:left+1,sign:'−',text:x[left++]});removed++
      }else{
        rows.push({right:right+1,sign:'+',text:y[right++]});added++
      }
    }
    return {rows,added,removed}
  }
  async function readText(d,v,signal) {
    if(!v||v.size>1024*1024)throw new Error('请选择两个不超过 1 MiB 的文本版本。');
    const res=await fetch(d.url(v.id),{cache:'no-store',signal});
    if(!res.ok)throw new Error('版本读取失败，请刷新后重新核对。');
    const bytes=await res.arrayBuffer();
    try {
      const text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);
      if(!text.includes('\0'))return text.replace(/\r\n?/g,'\n')
    } catch {}
    throw new Error('仅支持 UTF-8 纯文本对比。请下载其他格式的版本后比较。')
  }

  window.CollectionsPanel = {
    props,
    data:()=>({busy:false,error:'',message:'',task:null}),
    computed:{
      d(){return this.drive},
      x(){return this.d.collectionDialog},
      f(){return this.x&&this.d.map[this.x.id]},
      versions(){
        const list=versionOptions(this.d,this.x?.id);
        return list.sort((a,b)=>Number(b.id===this.f?.current)-Number(a.id===this.f?.current))
      },
      shareOptions(){
        const result=new Map();
        if(this.x?.screen==='share'){
          for(const n of this.x.items)result.set(n.id,[]);
          for(const v of this.d.s.versions)result.get(v.node)?.push(v)
        }
        return result
      },
      recipients(){
        const files=[];
        for(const n of this.x.items){
          const v=this.shareOptions.get(n.id).find(v=>v.id===n.version);
          if(!v)return null;
          files.push(v);
          const live=this.d.map[n.id]?.live;
          if(live)files.push(live)
        }
        return {count:files.length,bytes:totalSize(files)}
      },
      held(){
        const map={};
        for(const link of this.d.shareList)if(!link.expired)for(const e of link.files)(map[e.version] ||= []).push(link);
        return map
      },
      title(){
        const names={
          timeline:'历史版本',metadata:'版本设置',clean:'清理历史版本',diff:'文本差异',
          restoreVersion:'恢复为当前版本',deleteVersion:'彻底删除历史版本',
          share:'创建分享链接',created:'分享链接已创建',revoke:'撤销链接',grant:'允许局域网访问'
        };
        return names[this.x?.screen]
      },
      exactExpiry(){return now()+86400*Number(this.x.days||0)},
      candidates(){
        const ids=new Set(this.x?.plan?.ids||[]);
        return this.versions.filter(v=>ids.has(v.id))
      }
    },
    watch:{
      x:{
        immediate:true,
        handler(next){
          this.error='';this.message='';
          this.$nextTick(()=>{
            const el=this.$refs.dialog;
            if(!el)return;
            if(next)openDriveDialog(el);
            if(!next&&el.open)el.close();
          })
        }
      }
    },
    beforeUnmount(){this.task?.abort()},
    methods:{
      linkTitle,
      back(){this.d.collectionDialog=this.x.origin||null},
      requested(v){this.message='已请求下载版本 '+v.id+'，请在浏览器中确认。'},
      done(){
        if(this.busy&&!this.task)return;
        this.task?.abort();this.task=null;this.busy=false;
        this.d.collectionDialog=null
      },
      timeline(){this.d.showVersions(this.f)},
      edit(screen,v){
        this.d.collectionDialog={screen,id:this.f.id,rev:this.f.rev,v,
          note:v?.note,keep:v?.keep,policy:'count',amount:3,plan:null}
      },
      review(){
        this.error='';this.x.plan=null;this.x.confirmed=false;
      },
      async preview(){
        if(this.busy)return;
        this.review();this.busy=true;
        const {id,rev,policy,amount}=this.x;
        try{this.x.plan=await send({action:'collPreview',id,rev,policy,amount})}
        catch(e){this.error=e.message}finally{this.busy=false}
      },
      async copy(){
        this.error='';
        try{await navigator.clipboard.writeText(this.d.link(this.x.token));this.message='已复制本机链接。'}
        catch{this.$refs.link?.select();this.error='不能自动复制，请手动复制选中的链接。'}
      },
      async startDiff(){
        const x=this.x;
        if(this.busy||x.left===x.right)return;
        this.busy=true;this.error='';x.diff=null;
        const controller=new AbortController();this.task=controller;
        try{
          const [a,b]=await Promise.all([x.left,x.right].map(id=>readText(this.d,this.versions.find(v=>v.id===id),controller.signal)));
          if(this.x===x)x.diff=compareLines(a,b)
        }catch(e){if(this.x===x)this.error=e.message}
        finally{if(this.task===controller){this.busy=false;this.task=null}}
      },
      diff(v){
        const left=v||this.versions.find(v=>v.id!==this.f.current);
        this.d.collectionDialog={screen:'diff',id:this.f.id,left:left.id,right:this.f.current,diff:null};
        this.$nextTick(()=>this.startDiff())
      },
      async submit(){
        if(this.busy)return;
        const x=this.x,d=this.d;
        if(x.screen==='diff')return this.startDiff();
        if(x.screen==='clean'&&!x.plan)return this.preview();
        this.busy=true;this.error='';this.message='';
        try{
          if(x.screen==='share'){
            const {items,days,code}=x;
            const r=await d.run({action:'collShare',items,days,code},x);
            // One selected Live Photo contributes two downloadable versions.
            const link=d.shareList.find(link=>link.id===r.id);
            if(!link)throw Error('分享链接已不可用，请刷新分享管理。');
            d.collectionDialog={screen:'created',token:link.token,expires:link.expires,count:link.files.length,origin:x.origin};
          }else if(x.screen==='grant'){
            await d.run({action:'lanShare',revision:x.revision,id:x.link.id,rev:x.link.rev,value:true},x,
              {success:'已允许该链接通过局域网访问',detail:linkTitle(x.link)});
            d.collectionDialog=null;
          }else if(x.screen==='revoke'){
            const items=x.links.map(({id,rev})=>({id,rev}));
            await d.run({action:'collRevoke',items},x);
            d.feedback('已撤销 '+items.length+' 条分享链接');this.back();
          }else{
            const args={id:x.id,rev:x.rev,version:x.v?.id};
            if(x.screen==='metadata')await d.run({...args,action:'collVersion',note:x.note,keep:x.keep},x);
            else if(x.screen==='clean'){
              if(!x.plan.ids.length||!x.confirmed||x.rev!==this.f?.rev)return;
              await d.run({...args,action:'collClean',policy:x.policy,amount:x.amount,ids:x.plan.ids},x);
            }else if(['restoreVersion','deleteVersion'].includes(x.screen)){
              await d.run({...args,action:x.screen},x);
            }else return;
            this.timeline();
            this.$nextTick(()=>{this.message=x.screen==='clean'?'已清理 '+x.plan.ids.length+' 个历史版本，释放配额 '+d.bytes(x.plan.bytes)+'。':d.notice})
          }
        }catch(e){this.error=e.message}
        finally{this.busy=false}
      }
    },
    template:`
    <dialog ref="dialog" class="collection-dialog" aria-labelledby="collection-title" @cancel.prevent="done">
      <form v-if="x" @submit.prevent="submit">
        <div class="line-between">
          <h2 id="collection-title">{{title}}</h2>
          <button type="button" class="icon-btn" :disabled="busy&&!task" aria-label="关闭" @click="done"><ic n="X"></ic></button>
        </div>
        <div v-if="error" role="alert" class="error">{{error}}</div>
        <div v-if="message" role="status" class="collection-ok">{{message}}</div>
        <template v-if="x.screen==='share'">
          <strong v-if="recipients">接收者可下载 {{recipients.count}} 份文件 · {{d.bytes(recipients.bytes)}}</strong>
          <p v-else class="error">所选版本已不可用，请重新选择。</p>
          <p>仅限本机 · {{x.code?'持有链接和访问码':'持有链接'}}即可下载。改名或更新不会改变分享内容。</p>
          <p v-if="x.items.some(n=>d.map[n.id]?.photo||d.map[n.id]?.media)" class="notice">分享原件可能公开照片或视频中的 GPS 坐标和其他拍摄信息。实况照片会同时分享配套视频。人物标记与相册信息保持私有。</p>
          <div class="collection-list">
            <label v-for="n in x.items" :key="n.id">
              <strong>{{n.name}}<small v-if="d.map[n.id]?.live"> · 同时分享 {{d.map[n.id].live.name}}（{{d.bytes(d.map[n.id].live.size)}}）</small></strong>
              <select v-model="n.version" :disabled="busy" :aria-label="'分享版本 · '+n.name">
                <option v-for="v in shareOptions.get(n.id)" :key="v.id" :value="v.id">版本 {{v.id}}{{d.map[n.id]?.current===v.id?' · 当前':' · 历史'}} · {{d.stamp(v.created)}} · {{d.bytes(v.size)}}</option>
              </select>
            </label>
          </div>
          <div class="collection-pair">
            <label>有效天数<input type="number" min="1" max="3650" required v-model.number="x.days" :disabled="busy"></label>
            <label>访问码（可选）<input v-model="x.code" maxlength="32" :disabled="busy" autocomplete="off" placeholder="留空则持有链接即可下载"></label>
          </div>
          <p class="muted">预计 {{d.stamp(exactExpiry)}} 到期。移入回收站会撤销涉及该文件的整条链接。{{x.code?'访问码无法找回，请单独保存。':'建议设置访问码。'}}</p>
          <footer>
            <button type="button" @click="back" :disabled="busy">取消</button>
            <button class="btn primary" :disabled="busy||!recipients">{{busy?'正在创建…':'创建分享链接'}}</button>
          </footer>
        </template>
        <template v-else-if="x.screen==='created'">
          <p>已固定 {{x.count}} 个文件版本，{{d.stamp(x.expires)}} 到期。可在分享管理暂停、撤销或修改访问范围。</p>
          <input v-if="!d.s.remote" ref="link" readonly :value="d.link(x.token)" aria-label="本机链接" @click="$event.target.select()">
          <footer>
            <button type="button" @click="done();d.go('shares')">分享管理</button>
            <button type="button" @click="back">{{x.origin?'返回时间线':'完成'}}</button>
            <button type="button" v-if="!d.s.remote" class="btn primary" @click="copy">复制链接</button>
          </footer>
        </template>
        <template v-else-if="x.screen==='grant'">
          <strong>链接 {{x.link.id}} · {{x.link.files.length}} 份文件 · {{d.bytes(x.link.bytes)}}</strong>
          <p>访问范围将从本机扩大到 {{x.address}} 所在的局域网。{{x.link.protected?'接收者仍需输入访问码。':'任何持有链接的人都能下载。'}}</p>
          <div class="collection-list">
            <div v-for="e in x.link.files" :key="e.version">{{e.name}} · 版本 {{e.version}} · {{d.bytes(e.size)}}</div>
          </div>
          <p class="notice">局域网使用明文 HTTP，请只在可信网络开放。关闭局域网或重启服务会取消授权。{{x.link.paused?'当前已暂停，恢复分享后才能下载。':''}}</p>
          <footer><button type="button" @click="done" :disabled="busy">取消</button>
            <button class="btn primary" :disabled="busy">{{busy?'正在授权…':'确认允许局域网访问'}}</button>
          </footer>
        </template>
        <template v-else-if="x.screen==='revoke'">
          <p class="error">将永久撤销以下 {{x.links.length}} 条链接。正在传输的分享下载将停止，已传出的内容无法召回。原文件和版本保持不变。</p>
          <div class="collection-list">
            <div v-for="r in x.links" :key="r.id">
              <strong>{{linkTitle(r)}} · 链接 {{r.id}}</strong>
              <div v-for="e in r.files" :key="e.version">{{e.name}} · 版本 {{e.version}} · {{d.bytes(e.size)}}</div>
            </div>
          </div>
          <footer>
            <button type="button" @click="back" :disabled="busy">取消</button>
            <button class="btn danger" :disabled="busy">{{busy?'正在撤销…':'撤销链接'}}</button>
          </footer>
        </template>
        <p class="notice" v-else-if="!f||f.trash">文件已移除，请关闭此窗口并刷新。</p>
        <template v-else-if="x.screen==='timeline'">
          <div class="line-between"><strong>{{f.name}}</strong><span class="badge">历史 {{versions.length-1}} 版 · 占用 {{d.bytes(f.history)}}</span></div>
          <small v-if="versions.length===1">目前只有当前版本。上传新版本后，可在这里比较或恢复旧版。</small>
          <div class="actions" v-if="versions.length>1">
            <button type="button" class="btn soft" @click="diff()">文本差异</button>
            <button type="button" class="btn" @click="edit('clean')">清理历史版本</button>
          </div>
          <ol class="version-timeline">
            <li v-for="v in versions" :key="v.id" :class="{current:v.id===f.current}">
              <div class="actions">
                <strong>版本 {{v.id}}</strong>
                <span v-if="v.id===f.current" class="badge">当前版本</span>
                <small v-else>历史版本</small>
                <span v-if="v.keep" class="badge">指定保留</span>
                <span v-if="held[v.id]" class="badge">分享保护 · {{held[v.id].length}} 条链接</span>
                <small>{{d.stamp(v.created)}} · {{d.bytes(v.size)}}</small>
              </div>
              <p class="version-note" v-if="v.note">{{v.note}}</p>
              <div class="actions">
                <a class="link" :href="d.url(v.id)" @click="requested(v)">下载</a>
                <button type="button" class="link" @click="edit('metadata',v)">版本设置</button>
                <button type="button" class="link" @click="d.shareSelection([f],v.id)">分享此版本</button>
                <template v-if="v.id!==f.current">
                  <button type="button" class="link" @click="diff(v)">文本差异</button>
                  <button type="button" class="link" @click="edit('restoreVersion',v)">恢复为当前版本</button>
                  <button type="button" v-if="!v.keep&&!held[v.id]" class="link danger" @click="edit('deleteVersion',v)">彻底删除</button>
                </template>
              </div>
              <div v-for="link in held[v.id]" :key="link.id" class="collection-link">
                <small>链接 {{link.id}} · {{linkTitle(link)}} · {{link.paused?'已暂停':'分享中'}} · {{d.stamp(link.expires)}} 到期</small>
                <button type="button" class="link danger" @click="d.reviewRevocation([link])">撤销链接</button>
              </div>
            </li>
          </ol>
          <p class="muted">当前版本、指定保留的版本、有效或已暂停链接使用的版本不会被清理。恢复旧版会将原当前版转为历史版本。</p>
        </template>
        <template v-else-if="x.screen==='diff'">
          <div class="collection-pair">
            <label v-for="key in ['left','right']" :key="key">{{key==='left'?'原版本':'对比版本'}}
              <select v-model="x[key]" @change="x.diff=null" :disabled="busy">
                <option v-for="v in versions" :key="v.id" :value="v.id">版本 {{v.id}} · {{d.stamp(v.created)}}</option>
              </select>
            </label>
          </div>
          <small>支持每份不超过 1 MiB 的 UTF-8 文本。忽略换行格式差异，左列为原行号，右列为对比行号。</small>
          <template v-if="x.diff">
            <strong>{{x.diff.added||x.diff.removed?'新增 '+x.diff.added+' 行 · 删除 '+x.diff.removed+' 行':'两个版本的文本相同'}}</strong>
            <div class="collection-diff" tabindex="0">
              <div v-for="(line,i) in x.diff.rows" :key="i" :class="{added:!line.left,removed:!line.right}">
                <span>{{line.left}}</span><span>{{line.right}}</span><span>{{line.sign}}</span><code>{{line.text}}</code>
              </div>
            </div>
          </template>
          <footer><button type="button" @click="timeline" :disabled="busy">返回时间线</button>
            <button class="btn primary" :disabled="busy||x.left===x.right">{{busy?'正在对比…':'对比文本'}}</button>
          </footer>
        </template>
        <template v-else-if="x.screen==='clean'">
          <p>只清理“{{f.name}}”的历史版本。当前版本、指定保留和正在分享或暂停分享的版本会跳过。</p>
          <p v-if="x.rev!==f.rev" class="notice">版本或分享状态已变化，请返回时间线重新选择。</p>
          <div class="collection-pair">
            <label>清理方式<select v-model="x.policy" @change="review" :disabled="busy">
              <option value="count">按保留数量</option><option value="days">按存放时间</option>
            </select></label>
            <label>{{x.policy==='count'?'保留最近几个历史版本':'清理多少天前的历史版本'}}
              <input type="number" :min="x.policy==='count'?0:1" :max="x.policy==='count'?1000000:36500" v-model.number="x.amount" @input="review" :disabled="busy" required>
            </label>
          </div>
          <template v-if="x.plan">
            <strong>将删除 {{candidates.length}} 个历史版本，释放个人配额 {{d.bytes(x.plan.bytes)}}。</strong>
            <p v-if="x.plan.skipped.length" class="muted">已跳过受保护的版本 {{x.plan.skipped.join('、')}}。</p>
            <div v-if="candidates.length" class="collection-list">
              <div v-for="v in candidates" :key="v.id">版本 {{v.id}} · {{d.stamp(v.created)}} · {{d.bytes(v.size)}} {{v.note}}</div>
            </div>
            <p class="error" v-if="candidates.length">彻底删除后无法恢复。相同内容仍被其他项目使用时，磁盘空间不会随之释放。</p>
            <label v-if="candidates.length"><input type="checkbox" v-model="x.confirmed" :disabled="busy||x.rev!==f.rev">我已核对这 {{candidates.length}} 个待删除的历史版本</label>
          </template>
          <footer>
            <button type="button" @click="timeline" :disabled="busy">返回时间线</button>
            <button v-if="x.plan" type="button" @click="preview" :disabled="busy">重新预览</button>
            <button v-if="x.plan" class="btn danger" :disabled="busy||!candidates.length||x.rev!==f.rev||!x.confirmed">确认彻底删除</button>
            <button v-else class="btn primary" :disabled="busy">{{busy?'正在核对…':'预览清理'}}</button>
          </footer>
        </template>
        <template v-else>
          <p>{{f.name}} · 版本 {{x.v.id}} · {{d.bytes(x.v.size)}}</p>
          <template v-if="x.screen==='metadata'">
            <label>版本备注<textarea rows="3" maxlength="1000" v-model="x.note" placeholder="记录这一版改了什么" :disabled="busy"></textarea></label>
            <label><input type="checkbox" v-model="x.keep" :disabled="busy">指定保留</label>
            <p class="muted">指定保留可以防止历史清理和替换时丢失此版本。彻底删除整个文件仍会删除其所有版本。备注仅自己可见。</p>
          </template>
          <p v-if="x.screen==='restoreVersion'" class="notice">将该版本恢复为当前版本。原当前版仍可在时间线下载，已有链接不受影响。</p>
          <p v-if="x.screen==='deleteVersion'" class="error">确认后将彻底删除此版本及其备注，释放个人配额 {{d.bytes(x.v.size)}}，无法恢复。当前版本及其他历史版本保留。</p>
          <footer><button type="button" @click="timeline" :disabled="busy">取消</button>
            <button :class="x.screen==='deleteVersion'?'btn danger':'btn primary'" :disabled="busy">{{busy?'正在处理…':x.screen==='metadata'?'保存版本设置':title}}</button></footer>
        </template>
      </form>
    </dialog>`
  };

  window.SharesPage={
    props,
    data:()=>({selected:[],busy:false,manual:null,filter:'all',linkStates}),
    computed:{
      d(){return this.drive},
      counts(){
        const counts={all:this.d.shareList.length,active:0,paused:0,expired:0};
        for(const r of this.d.shareList)counts[r.state]++;
        return counts
      },
      links(){return this.d.shareList.filter(r=>this.filter==='all'||this.filter===r.state)},
      checked(){return this.links.filter(r=>this.selected.includes(r.id))}
    },
    watch:{
      filter(){this.selected=[];this.manual=null},
      links(){
        const visible=new Set(this.links.map(r=>r.id));
        this.selected=this.selected.filter(id=>visible.has(id))
      }
    },
    methods:{
      linkTitle,
      toggleAll(e){this.selected=e.target.checked?this.links.map(r=>r.id):[]},
      async grant(r){
        if(this.busy)return;
        if(!r.lan){
          this.d.collectionDialog={screen:'grant',link:r,address:this.d.s.lan,revision:this.d.s.lanRevision};
          return
        }
        this.busy=true;this.manual=null;
        try{
          await this.d.run({action:'lanShare',revision:this.d.s.lanRevision,id:r.id,rev:r.rev,value:false},
            null,{success:'已关闭该链接的局域网访问',detail:linkTitle(r)})
        }catch{}finally{this.busy=false}
      },
      async copy(r,lan){
        const url=lan?this.d.s.lan+'/#share/'+r.token:this.d.link(r.token);
        this.manual=null;
        try{await navigator.clipboard.writeText(url);this.d.feedback('已复制'+(lan?'局域网':'本机')+'链接')}
        catch{this.manual={id:r.id,url,lan};this.d.feedback('请选中链接手动复制')}
      }
    },
    template:`
      <section class="panel card stack collection-shares">
        <div class="line-between">
          <h2>分享链接 · {{counts.all}}</h2>
          <label><input type="checkbox" :checked="d.prefs.shareReminders!==false" :disabled="d.savingPreferences"
            @change="d.savePrefs({shareReminders:$event.target.checked})">分享到期提醒</label>
        </div>
        <p class="muted">每条链接固定分享时的文件名和版本。暂停后可以恢复，撤销或到期后需重新创建。</p>
        <p class="notice" v-if="d.shareDueCount">{{d.shareDueCount}} 条链接将在 3 天内到期。到期后不能恢复，可重新选择文件创建分享。</p>
        <div v-if="!counts.all" class="empty"><ic n="Link"></ic><strong>没有分享链接</strong>
          <span>在文件列表选中一个或多个文件，点击“分享链接”。</span>
          <button class="link" @click="d.go('files')">我的文件</button>
        </div>
        <div class="line-between" v-else>
          <label>分享状态
            <select v-model="filter" aria-label="分享状态">
              <option v-for="(label,key) in linkStates" :value="key" :key="key">{{label}} · {{counts[key]}}</option>
            </select>
          </label>
          <div v-if="links.length" class="actions">
            <label><input type="checkbox" :checked="checked.length===links.length"
              :indeterminate="checked.length>0&&checked.length!==links.length" @change="toggleAll">全选当前结果 · 已选 {{checked.length}} 条</label>
            <button class="btn" :disabled="!checked.length||busy" @click="d.reviewRevocation(checked)">批量撤销</button>
          </div>
          <p v-else role="status">没有“{{linkStates[filter]}}”的链接。<button class="link" @click="filter='all'">查看全部</button></p>
        </div>
        <article v-for="r in links" class="collection-share" :key="r.id">
          <div class="line-between">
            <label><input type="checkbox" :value="r.id" v-model="selected"><strong>{{linkTitle(r)}}</strong></label>
            <span class="badge" :class="'share-'+r.state">{{linkStates[r.state]}}</span>
          </div>
          <div>链接 {{r.id}} · {{r.files.length===1?'版本 '+r.version:'固定清单'}} · {{d.bytes(r.bytes)}} · {{d.stamp(r.expires)}} 到期
            <strong v-if="r.due" class="collection-due">即将到期</strong>
          </div>
          <small v-if="!r.expired">{{r.lan?'本机和局域网':'仅本机'}} · {{r.protected?'需要访问码':'持有链接即可下载'}}{{r.paused?' · 暂停期间无法下载':''}}</small>
          <details v-if="r.files.length>1">
            <summary>查看固定清单</summary>
            <div class="collection-list">
              <span v-for="e in r.files" :key="e.version">{{e.name}} · 版本 {{e.version}} · {{d.bytes(e.size)}}</span>
            </div>
          </details>
          <div class="actions">
            <template v-if="!r.expired">
              <button v-if="!d.s.remote" @click="copy(r,false)">复制本机链接</button>
              <button v-if="r.lan" @click="copy(r,true)">复制局域网链接</button>
              <button :disabled="d.pendingAction('pauseShare',r.id)" @click="d.pauseShare(r)">{{r.paused?'恢复分享':'暂停分享'}}</button>
              <button v-if="d.s.lan" :disabled="busy" @click="grant(r)">{{r.lan?'关闭局域网访问':'允许局域网访问'}}</button>
            </template>
            <button class="link danger" :disabled="busy||d.pendingAction('pauseShare',r.id)" @click="d.reviewRevocation([r])">撤销链接</button>
          </div>
          <label v-if="manual?.id===r.id&&(!manual.lan||r.lan)&&!r.expired">选中链接手动复制
            <input readonly :value="manual.url" @click="$event.target.select()">
          </label>
        </article>
      </section>`
  };

  window.PublicShare={
    props:{token:String},
    data:()=>({code:'',data:null,busy:false,error:'',notice:''}),
    methods:{
      totalSize,
      bytes(n){return asBytes(n)},
      stamp(n){return new Date(n*1000).toLocaleString('zh-CN')},
      async list(){
        if(this.busy)return;
        this.busy=true;this.error='';this.notice='';
        try{this.data=await request('/api/share-list',{token:this.token,code:this.code})}
        catch(e){this.error=e.message;this.data=null}
        finally{this.busy=false}
      },
      reset(){this.data=null;this.code='';this.notice='';this.error=''}
    },
    template:`
      <section class="login-page">
        <div class="login-card collection-public">
          <brand></brand>
          <h1>下载分享文件</h1>
          <form v-if="!data" @submit.prevent="list">
            <p class="muted">先查看分享清单，再选择要下载的文件。</p>
            <label>访问码（未设置时留空）<input v-model="code" :disabled="busy" type="password" autocomplete="off"></label>
            <button class="btn primary" :disabled="busy">{{busy?'正在核对…':'查看分享清单'}}</button>
          </form>
          <template v-else>
            <p class="muted">{{data.entries.length}} 份文件 · {{bytes(totalSize(data.entries))}} · {{stamp(data.expires)}} 到期</p>
            <div class="collection-list">
              <form v-for="e in data.entries" :key="e.version" method="post" action="/api/public"
                target="_blank" @submit="notice='已请求下载 '+e.name+'，请在浏览器中确认。'">
                <input type="hidden" name="token" :value="token">
                <input type="hidden" name="code" :value="code">
                <input type="hidden" name="version" :value="e.version">
                <div><strong>{{e.name}}</strong><br><small>版本 {{e.version}} · {{bytes(e.size)}}</small></div>
                <button class="btn soft"><ic n="Download"></ic>下载</button>
              </form>
            </div>
            <div class="actions">
              <button @click="list" :disabled="busy">{{busy?'正在刷新…':'刷新清单'}}</button>
              <button @click="reset" :disabled="busy">退出清单</button>
            </div>
          </template>
          <div role="status" v-if="notice" class="collection-ok">{{notice}}</div>
          <div role="alert" class="error" v-if="error">{{error}}</div>
        </div>
      </section>`
  };
})();
