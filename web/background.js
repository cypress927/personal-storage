// This page observes durable jobs. Pausing a queue never changes which
// indexes can be searched, and resuming a queue never clears narrower pauses.
(() => {
  const titles={documents:'文档正文',ocr:'图片与视频文字',meta:'拍摄信息',speech:'视频语音',geo:'地理位置',visual:'以图搜图',faces:'人脸',scenes:'场景与物体',semantic:'语义搜索',similar:'相似图片'};
  const settings=[
    ['workers','并行处理',[[1,'顺序处理'],[2,'文档与媒体可同时处理']]],
    ['delay','任务间隔',[[500,'节能 · 500 毫秒'],[100,'均衡 · 100 毫秒'],[0,'连续处理']]],
    ['memory','分析内存预算',[[512,'512 MiB'],[1024,'1 GiB'],[2048,'2 GiB']]],
    ['retry','失败后自动重试',[[0,'只手动重试'],[1,'1 次'],[3,'3 次']]]
  ];
  const differs=(a,b)=>settings.some(([key])=>a[key]!==b[key]);
  window.adminDestinations['后台索引']=['暂停全部索引','索引资源设置',...settings.map(([,title])=>title)];
  window.BackgroundPanel={
    props:{state:Object,run:Function,site:Boolean,refresh:Function},
    emits:['settings','changes'],
    data(){
      const limits=this.state.background.limits;
      return {titles,settings,busy:false,message:'',error:'',note:'',base:{...limits},draft:{...limits}};
    },
    computed:{
      info(){return this.state.background},
      controls(){return this.site?this.info.site:this.info.mine},
      pending(){return this.site?this.info.pending:this.info.personal},
      failed(){
        if(this.site)return this.info.failed;
        const counts={};
        for(const p of this.info.problems)counts[p.kind]=(counts[p.kind]||0)+1;
        return counts;
      },
      changed(){return settings.filter(([key])=>this.draft[key]!==this.base[key]).length},
      stale(){return differs(this.base,this.info.limits)},
      isDefault(){return !differs(this.draft,this.info.defaults)}
    },
    watch:{
      changed(count){this.$emit('changes',count)},
      'info.limits'(limits){
        if(this.stale&&!this.changed)this.loadLimits(limits);
      }
    },
    methods:{
      loadLimits(limits){
        this.draft={...limits};
        this.base={...limits};
        this.note='';
      },
      restore(){
        this.draft={...this.info.defaults};
        this.note=this.changed?'已填入默认值，尚未保存。':'已撤销修改，当前设置就是默认值。';
      },
      async discard(){
        const stale=this.stale;
        if(stale){
          this.busy=true;
          try{
            if(!await this.refresh()){this.note='重新读取失败，修改仍然保留。';return}
          }finally{this.busy=false}
        }
        this.loadLimits(this.info.limits);
        this.note=stale?'已读取最新设置。':'已撤销修改。';
      },
      async save(payload,note){
        if(this.busy)return;
        const resources=payload.action==='indexLimits';
        this.error=this.message=this.note='';this.busy=true;
        try{
          await this.run({global:this.site,...payload},resources?this.draft:null);
          if(resources){
            this.loadLimits(this.info.limits);
            this.note=note;
          }else this.message=note;
        }catch(e){
          if(resources&&!e.unconfirmed)await this.refresh();
          this.error=e.message;
        }finally{this.busy=false}
      },
      set(category){
        const paused=!this.controls[category];
        return this.save({action:'indexPause',category,paused},(paused?'已暂停':'已解除暂停 · ')+(titles[category]||'全部后台索引'));
      },
      disabled(k){
        const settings=k==='documents'||k==='ocr'?this.state.settings:this.state.photoSettings;
        return settings[k]===false;
      },
      holds(k){
        const reasons=[];
        if(this.disabled(k))reasons.push('功能已关闭');
        if(!this.site&&(this.info.site.all||this.info.site[k]))reasons.push('管理员已暂停');
        if(this.controls.all||this.controls[k])reasons.push('已暂停');
        return reasons;
      }
    },
    template:`
    <section class="panel card stack index-panel">
      <div class="line-between" data-setting="暂停全部索引">
        <h2>后台索引</h2>
        <button :disabled="busy" @click="set('all')">{{controls.all?'继续全部索引':'暂停全部索引'}}</button>
      </div>
      <p class="muted">{{site?'管理所有账号。个人暂停仍由本人解除。':'仅管理我的任务。全站暂停由管理员解除。'}}关闭网页后主机继续处理。同一账号的相同内容按索引类别合计一次。暂停后停止接新任务，未发布的结果会在继续时重新处理，已有结果仍可搜索。</p>
      <div class="index-summary" :class="{paused:controls.all||(!site&&info.site.all)}">
        <strong>{{site?'全站':'我的任务'}} · {{controls.all?'已全部暂停':'按各项设置处理'}}</strong>
        <span v-if="!site&&info.site.all">管理员已暂停全部索引</span>
        <span v-if="controls.all">继续全部后，单独暂停的项目仍会等待。</span>
      </div>
      <p role="status" class="index-result" :class="error?'error':'muted'">{{error||message||'继续只解除当前暂停。已关闭的功能仍需单独开启。'}}</p>
      <div class="line-between index-kind" v-for="(title,k) in titles" :key="k">
        <div>
          <strong>{{title}}</strong>
          <span v-for="reason in holds(k)" class="badge" :key="reason">{{reason}}</span>
          <small v-if="k==='similar'">在整理与查找中手动启动</small>
          <small v-else>待处理 {{pending[k]||0}} · 失败 {{failed[k]||0}}</small>
        </div>
        <div class="actions">
          <button v-if="site&&failed[k]" @click="save({action:'indexRetry',category:k},'已安排重试'+title)" :disabled="busy">重试失败项</button>
          <button :aria-label="(controls[k]?'继续':'暂停')+title" :disabled="busy" @click="set(k)">{{controls[k]?'继续':'暂停'}}</button>
        </div>
      </div>
      <template v-if="site">
        <div class="actions">
          <button class="link" @click="$emit('settings','系统设置','内容搜索')">管理内容搜索</button>
          <button class="link" @click="$emit('settings','媒体索引')">管理媒体索引</button>
        </div>
        <hr>
        <h3>索引资源设置</h3>
        <div class="lib-grid">
          <label v-for="[k,title,options] in settings" :key="k" :data-setting="title">
            <span>{{title}} <small v-if="draft[k]!==base[k]">待保存</small></span>
            <select :aria-label="title" v-model.number="draft[k]" :disabled="busy" @change="note=''">
              <option v-for="[n,label] in options" :key="n" :value="n">{{label}}</option>
            </select>
          </label>
        </div>
        <p class="muted">画面分析始终逐项处理。内存预算限制解码尺寸和分析引擎的内存，不含模型和运行库。相似图片报告独立调度。</p>
        <p v-if="stale" role="alert" class="notice">资源设置已变化。重新读取会放弃本页修改。</p>
        <div class="actions">
          <button class="btn primary" :disabled="busy||stale||!changed" @click="save({action:'indexLimits',limits:draft,previous:base},'已保存索引资源设置')">保存资源设置</button>
          <button :disabled="busy||(!changed&&!stale)" @click="discard">{{stale?'重新读取':'撤销修改'}}</button>
          <button class="link" :disabled="busy||stale||isDefault" @click="restore">恢复默认值</button>
        </div>
        <p role="status" class="muted">{{note}}</p>
      </template>
      <template v-else-if="info.problems.length">
        <div class="line-between"><h3>需要重试</h3><button :disabled="busy" @click="save({action:'indexRetry',category:'all'},'已安排重试失败项')">重试失败项</button></div>
        <div class="line-between index-kind" v-for="p in info.problems" :key="p.id+'-'+p.kind">
          <div>
            <strong>{{state.nodes.find(n=>n.id===p.id)?.name}} · {{titles[p.kind]}}</strong>
            <small v-if="p.ids.length>1">包含相同内容的 {{p.ids.length}} 个项目，重试一次即可。</small>
            <small v-if="p.rebuild">重建失败，保留旧结果。</small>
            <p class="error">{{p.error}}</p>
          </div>
          <button :disabled="busy" @click="save({action:'indexRetry',category:p.kind,id:p.id},'已安排重试')">重试</button>
        </div>
      </template>
    </section>`
  };
})();
