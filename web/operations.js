'use strict'

window.OperationsPanel = {
  props:{ state:Object, run:Function, stamp:Function, bytes:Function, verify:Boolean, initialName:String },
  emits:['refresh','stop','backup','backups','selected','restore'],
  kinds:{scan:'定期巡检',backup:'计划备份'},
  modes:{off:'关闭',paused:'暂停',on:'开启'},
  data(){
    return {
      kinds:this.$options.kinds, modes:this.$options.modes, titles:window.jobLabels,
      metrics:{folders:'文件夹',files:'当前文件',trash:'回收站文件',versions:'全部版本',ready:'待保存上传',accounts:'账号',index:'文字索引条目',photos:'照片（含回收）',live:'实况视频',albums:'相册',photoIndex:'照片分析条目',bytes:'内容占用'},
      action:'',draft:{}, name:this.initialName||'', other:'', busy:false, error:'', status:'', reportKind:''
    }
  },
  computed:{
    ops(){return this.state.admin.ops},
    backups(){return [...this.state.admin.backups].sort((a,b)=>b.created-a.created)},
    latest(){
      return this.reportKind||Object.keys(this.ops.reports).sort((a,b)=>this.ops.reports[b].created-this.ops.reports[a].created)[0]
    },
    report(){return this.ops.reports[this.latest]},
    planned(){return this.backups.filter(b=>this.ops.archives.includes(b.name)).length},
    selected(){return this.backups.find(b=>b.name===this.name)},
    baselineExists(){return !this.other||this.backups.some(b=>b.name===this.other)},
    stalePlan(){return this.draft.kind&&this.draft.rev!==this.ops[this.draft.kind].rev},
    review(){return ['opsCompare','opsRehearse','opsUpgradeCheck'].includes(this.action)}
  },
  watch:{
    // Never silently replace a selected backup with another on refresh.
    initialName(name){this.name=name||''},
    name(name){
      if(this.other===name)this.other=''
      this.$emit('selected',name)
    }
  },
  methods:{
    label(b){return this.stamp(b.created)+' · '+(this.ops.archives.includes(b.name)?'计划':'独立')+' · '+this.bytes(b.size)+' · '+b.name},
    show(action,kind){
      if(this.busy||this.action)return
      this.status='';this.error=''
      this.action=action
      this.draft={action}
      if(kind){
        const {rev,hours,mode,keep}=this.ops[kind]
        Object.assign(this.draft,{kind,rev,hours,mode,keep})
      }
      if(action==='opsRunBackup')this.draft.rev=this.ops.backup.rev
      if(this.review)this.draft.name=this.name
      if(action==='opsCompare')this.draft.other=this.other
      this.$nextTick(()=>openDriveDialog(this.$refs.dialog,kind ? null : this.$refs.cancel))
    },
    hide(){
      if(this.busy)return
      this.$refs.dialog?.close()
      this.action=''
      this.draft={}
    },
    download(report){
      const data=new Blob([JSON.stringify(report,null,2)],{type:'application/json'})
      const a=document.createElement('a')
      a.href=URL.createObjectURL(data)
      a.download='cloud-drive-health-'+report.generatedUnixSeconds+'.json'
      document.body.append(a)
      try{a.click()}finally{a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}
    },
    async submit(){
      if(this.busy||!this.action||this.stalePlan)return
      this.busy=true;this.error=''
      try{
        const result=await this.run({...this.draft},this.draft)
        if(result.report)this.download(result.report)
        if(this.review)this.reportKind=this.action
        this.status=result.message||this.titles[this.action]+'已完成。'
        this.busy=false
        this.hide()
      }catch(e){
        this.error=e.message||'任务未完成，请核对状态后重试。'
        this.$emit('refresh')
      }finally{this.busy=false}
    }
  },
  template:`
    <div v-if="ops" class="ops stack">
      <div class="line-between ops-top">
        <span v-if="!verify" class="muted">主机运行时每分钟检查一次计划。停机期间错过的任务只补做一次。</span>
        <span v-else class="muted">检查与演练都不会替换当前站点。</span>
        <button class="link" @click="$emit('refresh')">刷新结果</button>
      </div>
      <div v-if="status" class="admin-tip" role="status">{{status}}</div>
      <div class="admin-split ops-cards" v-if="!verify">
        <section class="panel card stack" v-for="(title,k) in kinds" :key="k">
          <div class="line-between"><h2>{{title}}</h2><span class="badge" :class="{inactive:ops[k].mode!=='on'}">{{modes[ops[k].mode]}}</span></div>
          <dl class="ops-facts">
            <dt>执行周期</dt><dd>每 {{ops[k].hours}} 小时</dd>
            <dt>上次执行</dt><dd>{{ops[k].last?stamp(ops[k].last):'暂无记录'}}</dd>
            <dt>下次执行</dt><dd>{{ops[k].next?stamp(ops[k].next):'未安排'}}</dd>
            <template v-if="k==='scan'"><dt>校验记录</dt><dd>{{ops.verified}} / {{ops.objects}} 个内容对象</dd></template>
            <template v-else><dt>计划副本</dt><dd>已有 {{planned}} 份 · 最多 {{ops.backup.keep}} 份</dd></template>
          </dl>
          <p v-if="ops[k].message" :class="ops[k].ok?'admin-tip':'error'">{{ops[k].message}}</p>
          <p class="muted" v-if="k==='scan'">每批最多检查 64 个对象，读取约 64 MiB，大文件单独完成。新增、变化或 7 天未核验的内容会重新计算 SHA-256。</p>
          <p class="muted" v-else>新备份完成后才按上限清理最早的计划副本。手动备份独立保留，关闭计划不会删除备份。</p>
          <div class="actions">
            <button class="btn primary" @click="show('opsSchedule',k)">设置{{title}}</button>
            <button v-if="k==='scan'" data-setting="增量校验" @click="show('opsRunScan')">{{ops.scan.pending?'继续增量校验':'增量校验'}}</button>
            <button v-else @click="show('opsRunBackup')">执行计划备份</button>
            <button v-if="k==='backup'" class="link" @click="$emit('backups')">查看备份</button>
          </div>
        </section>
      </div>
      <template v-else>
      <section class="panel card stack">
        <div class="line-between ops-top">
          <h2>备份验证</h2>
          <button class="btn" @click="$emit('backup')">创建备份</button>
        </div>
        <template v-if="backups.length">
          <div class="admin-split">
            <label>选择待验证的备份
              <select v-model="name">
                <option disabled value="">请选择备份</option>
                <option disabled v-if="name&&!selected" :value="name">已不可用 · {{name}}</option>
                <option v-for="b in backups" :key="b.name" :value="b.name">{{label(b)}}</option>
              </select>
            </label>
            <label>差异检查的对照来源
              <select v-model="other">
                <option value="">当前网盘</option>
                <option disabled v-if="!baselineExists" :value="other">已不可用 · {{other}}</option>
                <option v-for="b in backups.filter(x=>x.name!==name)" :key="b.name" :value="b.name">{{label(b)}}</option>
              </select>
            </label>
          </div>
          <small v-if="selected">已选 {{name}}</small>
          <small v-if="(name&&!selected)||!baselineExists" class="error">所选备份或对照来源已不可用，请重新选择。</small>
        </template>
        <p class="muted" v-else>暂无备份。请先创建一份备份。</p>
        <div class="actions">
          <span data-setting="备份差异检查"><button :disabled="!selected||!baselineExists" @click="show('opsCompare')">备份差异检查</button></span>
          <span data-setting="恢复演练"><button class="btn primary" :disabled="!selected" @click="show('opsRehearse')">恢复演练</button></span>
          <button class="link" :disabled="!selected" @click="$emit('restore',name)">查看恢复步骤</button>
        </div>
        <template v-if="report">
          <hr>
          <h3>最近的验证结果</h3>
          <div class="actions"><button v-for="(item,k) in ops.reports" :key="k" :class="latest===k?'btn soft':'link'" @click="reportKind=k">{{titles[k]}}结果</button></div>
          <small>{{stamp(report.created)}} · {{report.result.name}}</small>
          <p v-if="selected&&report.result.name!==name" class="notice">这一结果来自另一份备份。请重新验证所选备份。</p>
          <p>{{report.result.message}}</p>
          <small>对照来源　{{report.result.baseline}}</small>
          <div class="admin-stats">
            <div>仅对照侧有<strong>{{report.result.beforeOnly}}</strong></div>
            <div>仅备份中有<strong>{{report.result.afterOnly}}</strong></div>
            <div>有变化文件<strong>{{report.result.changed}}</strong></div>
            <div>一致文件<strong>{{report.result.same}}</strong></div>
          </div>
          <p class="muted">按账号和文件编号比较当前文件及回收站文件，核对内容、版本编号、名称、上级目录、标签、收藏和描述。文件夹和历史版本不参与上述文件数对比。</p>
          <details>
            <summary>查看两侧统计</summary>
            <table class="data-table"><thead><tr><th>项目</th><th>对照侧</th><th>所选备份</th></tr></thead>
              <tbody><tr v-for="(title,k) in metrics" :key="k"><td>{{title}}</td>
                <td v-for="side in ['before','after']" :key="side">{{k==='bytes'?bytes(report.result[side][k]):report.result[side][k]}}</td>
              </tr></tbody>
            </table>
          </details>
        </template>
      </section>
      <details class="panel card">
        <summary data-setting="升级与回退">升级与回退 · 当前版本 {{ops.version}}</summary>
        <p>升级检查会核对数据库和文件引用，并用当前程序在独立目录演练恢复。开发版只接受与自身结构一致的数据库和备份。请为备份解包及新旧实例预留空间。</p>
        <div class="actions">
          <span data-setting="升级检查"><button :disabled="!selected" @click="show('opsUpgradeCheck')">升级检查</button></span>
          <button @click="show('opsHealth')">下载健康报告</button>
          <button class="danger" @click="$emit('stop')">安全停机</button>
        </div>
        <ol class="admin-steps">
          <li><h3>准备可回退的副本</h3><p>暂停自动计划，关闭局域网访问。创建手动备份并完成升级检查。等到安全停机完成后，再把原程序、整个 data 目录及可选的 models 目录复制到独立目录。旧目录完整保留。</p></li>
          <li><h3>在副本中启动新版本</h3><p>用来源可信、适合当前平台的新程序启动副本。如果数据库结构不匹配，请保留原目录，在空目录启动新程序。副本能启动时，核对文件、配额、任务和索引，运行“校验文件内容”和“恢复演练”后再恢复计划和访问范围。</p></li>
          <li><h3>需要回退时</h3><p>停止新程序。没有新增写入时，重新启动原目录的程序即可。已有新写入时先保留新目录，导出变更后再回退并核对。不要让旧程序直接打开已升级的数据库。</p></li>
        </ol>
      </details>
      </template>
      <dialog ref="dialog" @cancel.prevent="hide" aria-labelledby="ops-dialog-title">
        <form v-if="action" @submit.prevent="submit">
          <h2 id="ops-dialog-title">{{action==='opsSchedule'?'设置'+kinds[draft.kind]:titles[action]}}</h2>
          <fieldset v-if="action==='opsSchedule'" class="stack" :disabled="busy||stalePlan">
            <label>计划状态
              <select v-model="draft.mode"><option v-for="(label,m) in modes" :key="m" :value="m">{{label}}</option></select>
            </label>
            <label>执行周期（小时）<input v-model.number="draft.hours" type="number" min="1" max="8760" step="1" required></label>
            <template v-if="draft.kind==='backup'">
              <label>保留最近几份计划备份<input v-model.number="draft.keep" type="number" min="1" max="100" step="1" required></label>
              <p class="notice">下次成功执行计划备份后，将永久删除超出上限的旧计划副本。修改设置不会立即清理。手动备份不受影响。</p>
            </template>
            <p v-else class="notice">暂停会保留本轮进度。关闭会清除进度和校验记录，文件内容不受影响。</p>
            <p class="muted">开启后从保存时重新计算下次执行时间，未完成的巡检将在下一分钟继续。</p>
          </fieldset>
          <p v-else-if="action==='opsRunBackup'" class="notice">现在执行一次整站备份，完成后最多保留 {{ops.backup.keep}} 份计划副本，自动删除超出的旧计划副本。手动备份保持不变。本次执行不会开启已关闭或暂停的计划。</p>
          <p v-else-if="action==='opsRunScan'">只检查下一批内容。若处于暂停或关闭状态，后续批次需要手动继续。要立即复核所有摘要，请在存储维护中选择“校验文件内容”。</p>
          <p v-else-if="action==='opsHealth'">检查数据库与文件引用，下载包含版本、用量、对象数和计划状态的 JSON 报告。报告不包含路径、账号名、文件名、密码、链接或正文。</p>
          <template v-else-if="review">
            <p>所选备份　{{draft.name}}</p>
            <p v-if="action==='opsCompare'">对照来源　{{draft.other||'当前网盘'}}。将读取并校验备份，再比较文件和占用。</p>
            <p v-else>将在维护目录中解包，只操作隔离副本，完成后清理。请为约 {{bytes(selected?.size)}} 的备份内容和临时数据库留足空间。不会切换在线实例。</p>
          </template>
          <small v-if="action!=='opsSchedule'">处理时其他操作可能需要等待。<span v-if="action==='opsRunScan'||action==='opsRunBackup'">手动执行计划后会重新计算下次执行时间。</span></small>
          <p v-if="stalePlan&&!busy" class="error" role="alert">计划已变化，请取消后重新核对。</p>
          <p v-else-if="error" class="error" role="alert">{{error}}</p>
          <footer>
            <button type="button" ref="cancel" :disabled="busy" @click="hide">取消</button>
            <button type="submit" class="btn primary" :disabled="busy||stalePlan">{{busy?'处理中…':titles[action]}}</button>
          </footer>
        </form>
      </dialog>
    </div>
  `
}
window.adminDestinations['维护计划']=[...Object.values(window.OperationsPanel.kinds),'增量校验','执行计划备份']
