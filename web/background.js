// The page only observes durable work. No polling callback dispatches an item.
(() => {
  const titles={documents:'文档正文',ocr:'图片文字',geo:'地理位置',faces:'人脸',scenes:'场景与物体',semantic:'语义搜索',similar:'相似图片'};
  const settings=[
    ['workers','并行处理',[[1,'顺序处理'],[2,'文字文档与图片可同时处理']]],
    ['delay','任务间隔',[[500,'节能 · 500 毫秒'],[100,'均衡 · 100 毫秒'],[0,'连续处理']]],
    ['memory','分析内存预算',[[512,'512 MiB'],[1024,'1 GiB'],[2048,'2 GiB']]],
    ['retry','失败后自动重试',[[0,'只手动重试'],[1,'1 次'],[3,'3 次']]]
  ];
  window.BackgroundPanel={
    props:{state:Object,run:Function,site:Boolean},
    data(){return {titles,settings,busy:false,message:'',error:'',draft:{...this.state.background.limits}}},
    computed:{
      info(){return this.state.background},
      controls(){return this.site?this.info.site:this.info.mine},
      pending(){return this.site?this.info.pending:this.info.personal},
      changed(){return settings.some(([k])=>this.draft[k]!==this.info.limits[k])},
    },
    methods:{
      async save(payload,note){
        if(this.busy)return;
        this.error=this.message='';this.busy=true;
        try{await this.run({global:this.site,...payload});this.message=note}
        catch(e){this.error=e.message}finally{this.busy=false}
      },
      set(category){
        const paused=!this.controls[category];
        return this.save({action:'indexPause',category,paused},(paused?'已暂停':'已继续')+(titles[category]||'全部后台索引'));
      },
      stateOf(k){
        if((k==='ocr'||k==='documents'?this.state.settings:this.state.photoSettings)[k]===false)return '功能已关闭';
        if(!this.site&&(this.info.site.all||this.info.site[k]))return '管理员已暂停';
        if(this.controls.all||this.controls[k])return '已暂停';
        if(k==='similar')return '在整理与查找中手动启动';
        const failed=this.site?this.info.failed[k]:this.info.problems.filter(x=>x.kind===k).length;
        return '待处理 '+(this.pending?.[k]||0)+' · 失败 '+(failed||0)
      },
    },
    template:`
    <section class="panel card stack">
      <div class="line-between"><h2>后台索引</h2><button :disabled="busy" @click="set('all')">{{controls.all?'继续全部索引':'暂停全部索引'}}</button></div>
      <p class="muted">{{site?'全站控制，适用于所有账号。各账号手动暂停的项目仍需自行继续。':'只控制当前账号。'}}关闭页面后服务端仍会处理。暂停会等当前项完成，重启后保持暂停。暂停期间可搜索已有结果。</p>
      <div class="line-between" v-for="(title,k) in titles" :key="k">
        <div><strong>{{title}}</strong><small style="display:block">{{stateOf(k)}}</small></div>
        <div class="actions">
          <button v-if="site&&info.failed[k]" @click="save({action:'indexRetry',category:k},'已安排重试'+title)" :disabled="busy">重试失败项</button>
          <button :aria-label="(controls[k]?'继续':'暂停')+title" :disabled="busy" @click="set(k)">{{controls[k]?'继续':'暂停'}}</button>
        </div>
      </div>
      <template v-if="site">
        <h3>索引资源设置</h3>
        <div class="lib-grid">
          <label v-for="[k,title,options] in settings" :key="k">{{title}}
            <select v-model.number="draft[k]" :disabled="busy"><option v-for="[n,label] in options" :key="n" :value="n">{{label}}</option></select>
          </label>
        </div>
        <p class="muted">图片推理始终一次一项。内存预算用于限制图片解码尺寸和引擎堆大小，实际内存还包括模型和运行库。相似图片报告独立调度。</p>
        <div class="actions"><button class="btn primary" :disabled="busy||!changed" @click="save({action:'indexLimits',limits:draft},'已保存索引资源设置')">保存资源设置</button>
        <button :disabled="busy||!changed" @click="draft={...info.limits}">放弃修改</button></div>
      </template>
      <template v-else>
        <div class="line-between" v-for="p in info.problems" :key="p.id+'-'+p.kind">
          <div style="min-width:0;overflow-wrap:anywhere">{{state.nodes.find(n=>n.id===p.id)?.name}} · {{titles[p.kind]}}<p class="error">{{p.error}}</p></div>
          <button :disabled="busy" @click="save({action:'indexRetry',category:p.kind,id:p.id},'已安排重试')">重试</button>
        </div>
        <button v-if="info.problems.length" :disabled="busy" @click="save({action:'indexRetry',category:'all'},'已安排重试失败项')">重试失败项</button>
      </template>
      <p v-if="error||message" role="status" :class="error?'error':'notice'">{{error||message}}</p>
    </section>`
  };
})();
