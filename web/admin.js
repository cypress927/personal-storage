window.jobLabels={
  addUser: '添加账号', editUser: '编辑账号', adminSettings: '保存系统设置',
  maintenance: '检查与清理', backup: '创建备份', deleteBackup: '删除备份',
  stop: '确认停机', deletePrevious: '删除旧实例副本', deleteUser: '删除账号',
  verifyObjects: '校验文件内容', consolidate: '整理已有重复内容', rebuildIndex:'重建文字索引', clearIndex:'清除文字索引',
  siteIndexPause:'调整全站索引暂停状态', siteIndexRetry:'重试全站索引失败项', indexLimits:'保存索引资源设置',
  photoSettings:'更新媒体索引设置', photoClear:'清除媒体索引', photoRebuild:'重建媒体索引',
  opsScheduledBackup:'计划备份',opsScheduledScan:'定期巡检',opsSchedule:'保存计划',opsRunScan:'增量校验',opsRunBackup:'执行计划备份',opsCompare:'备份差异检查',opsRehearse:'恢复演练',opsUpgradeCheck:'升级检查',opsHealth:'下载健康报告',localAccess:'更改访问范围'
};
// The same names identify settings in search, the editor and the review.
const siteSettingGroups = {
  '文件与版本': [
    {key:'autoSave', title:'上传完成后自动保存', tip:'关闭后，新上传留在上传空间，等待手动保存。同名冲突始终需要手动处理。'},
    {key:'history', title:'保留历史版本', tip:'关闭后，新版本会替换当前版本。已保留的历史版本不受影响。'},
    {key:'dedup', title:'新写入去重', tip:'相同内容只存一份，配额仍按每份文件计算。关闭后不拆分已有副本。'}
  ],
  '内容搜索': [
    {key:'documents', title:'文档内容搜索', tip:'提取文档正文。关闭后暂停提取和匹配，保留已有索引。'},
    {key:'ocr', title:'图片与视频文字搜索', tip:'在本机识别图片及视频采样画面中的简体中文和英文。视频需要本机解码工具。关闭后暂停识别和匹配，保留已有索引。'}
  ],
  '保留期限': [
    {key:'resumeHours', title:'保留上传断点', unit:'小时', max:720, tip:'仅影响新上传，已有任务的期限不变。'},
    {key:'shareDays', title:'新链接默认有效期', unit:'天', max:365, tip:'已创建的链接保持原期限。'}
  ]
}
const siteFields = Object.values(siteSettingGroups).flat()
const adminGroups = {
  '站点': ['概览', '系统设置', '账号与配额', '管理记录'],
  '检索分析': ['后台索引', '媒体索引'],
  '存储恢复': ['存储维护', '备份与迁移', '外部备份', '维护计划']
}
const transferTabs = {
  '备份':['本机备份','创建备份','删除备份'],
  '备份验证':['备份差异检查','恢复演练','升级与回退','升级检查','下载健康报告'],
  '恢复':['从备份恢复整站'],
  '迁移':['迁移步骤','迁移前检查']
}
// The index and schedule editors register their own field names at load time.
window.adminDestinations = {
  '概览':['安全停机','数据目录'],
  '系统设置':[...siteFields.map(field => field.title),'内容搜索','访问范围','恢复默认值','离线重置站点设置'],
  '账号与配额':['添加账号','编辑账号','停用账号','删除账号','重置密码'],
  '管理记录':[],
  '存储维护':['去重存储','检查与清理','校验文件内容','整理已有重复内容','文字索引','重建文字索引','清除文字索引','删除旧实例副本'],
  '备份与迁移':Object.entries(transferTabs).flatMap(([tab, titles])=>[tab,...titles])
}

// The draft and its revision travel together. A background refresh may update
// the overview, but must not overwrite edits or give an old draft a new revision.
window.AdminPanel = {
  props: { state: Object, run: Function, refresh: Function, bytes: Function, stamp: Function },
  data() {
    return {
      adminGroups: this.state.remote?Object.fromEntries(Object.entries(adminGroups)
        .map(([group,items])=>[group,items.filter(item=>item!=='外部备份')])):adminGroups, transferTabs, section: '概览',
      transfer: '备份', backupName: '', pendingRestore:false,
      plans: window.OperationsPanel.kinds,
      modes: window.OperationsPanel.modes,
      titles: window.jobLabels,
      groups: siteSettingGroups,
      reading: false, settingsNote: '', indexChanges:0,
      draft: {}, base: {}, revision: null,
      modal: '', intent: null, review: false, account: {}, target: null,
      busy: false, stopping: false, status: '', failure: false, formError: ''
    }
  },
  computed: {
    admin() { return this.state.admin },
    ops() { return this.admin.ops },
    index() { return this.state.background },
    indexSummary() {
      if (this.index.site.all) return '全站已暂停'
      const paused = Object.keys(this.index.site).length
      return paused ? paused + ' 类已暂停' : '按各账号设置处理'
    },
    totalPending() { return Object.values(this.index.pending).reduce((a,b) => a+b, 0) },
    totalFailed() { return Object.values(this.index.failed).reduce((a,b) => a+b, 0) },
    saved() { return this.admin.users.reduce((n, u) => n + u.used, 0) },
    held() { return this.admin.users.reduce((n, u) => n + u.reserved, 0) },
    ready() { return Math.max(0, this.admin.logical - this.saved) },
    over() { return this.admin.users.filter(u => u.used + u.reserved > u.quota) },
    backups() { return [...this.admin.backups].sort((a, b) => b.created - a.created) },
    selectedBackup() { return this.backups.find(b=>b.name===this.backupName) },
    defaults() { return this.admin.defaults },
    changes() { return siteFields.filter(({key}) => this.draft[key] !== this.base[key]) },
    changed() { return !!this.changes.length },
    pendingSettings() {
      return [this.changed && '系统设置 · '+this.changes.length+' 项待保存',
        this.indexChanges && '后台索引 · '+this.indexChanges+' 项待保存'].filter(Boolean).join('　')
    },
    isDefault() { return siteFields.every(({key}) => this.draft[key] === this.defaults[key]) },
    stale() { return this.revision !== this.admin.settingsRev },
    canSave() { return this.changed && !this.stale && !this.stopping && !this.reading },
    draftSummary() {
      if (this.reading) return '正在读取当前设置…'
      if (this.stale) return '系统设置已变化。重新读取会放弃本页未保存的修改。'
      if (this.settingsNote) return this.settingsNote
      return this.changed ? this.changes.length + ' 项待保存，确认后对所有账号生效。' : '修改后可先核对，再保存。'
    },
    editing() { return this.modal === 'editUser' || this.modal === 'addUser' },
    quota() { return Math.round(Number(this.account.gb) * 1e9) },
    accountChanges() {
      if (!this.target || this.modal !== 'editUser') return []
      const u = this.target, a = this.account, changes = []
      if (this.quota !== u.quota) {
        changes.push('配额由 ' + this.bytes(u.quota) + ' 调整为 ' + this.bytes(this.quota) + '。')
        if (this.quota < u.used + u.reserved) changes.push('新配额低于当前占用。保留已有文件，清理出可用空间后才能新增内容。')
      }
      if (a.disabled !== u.disabled) changes.push(a.disabled
        ? '停用账号将结束所有登录会话，并撤销该账号的分享链接。重新启用不会恢复旧链接。'
        : '恢复该账号的登录权限。')
      if (a.password) changes.push('更换密码后，该账号的所有设备都需要重新登录。')
      return changes
    }
  },
  mounted() { this.restoreSection() },
  watch: {
    busy(value) {
      if (!value && this.pendingRestore) this.restoreSection()
    },
    formError(error) {
      if (error) this.$nextTick(() => this.$refs.formError?.focus())
    },
    'admin.settingsRev': {
      immediate: true,
      handler() { if (this.admin && (this.revision === null || !this.changed)) this.readSettings() }
    }
  },
  methods: {
    readSettings() {
      this.draft = { ...this.admin.settings }
      this.base = { ...this.draft }
      this.revision = this.admin.settingsRev
      this.settingsNote = ''
    },
    restoreDefaults() {
      this.draft = { ...this.defaults }
      this.settingsNote = this.changed ? '已填入默认值，尚未保存。' : '已撤销修改，当前设置就是默认值。'
    },
    async reloadSettings() {
      if (!this.stale) {
        this.readSettings()
        this.settingsNote = '已撤销修改，当前设置未改变。'
        return
      }
      if (await this.reload()) {
        this.readSettings()
        this.settingsNote = '已读取最新设置。'
      }
    },
    async reload() {
      if (this.reading) return false
      this.reading = true
      const section = this.section
      this.message('正在刷新…')
      try {
        const ok = await this.refresh()
        if (this.section === section) {
          if (!ok) this.message('读取失败，请检查连接后重试。', true)
          else this.message(section === '存储维护' ? '已刷新用量。' : '已读取最新状态。')
        }
        return ok
      } finally { this.reading = false }
    },
    displaySetting({key, unit}, values) {
      return unit ? values[key] + ' ' + unit : values[key] ? '开启' : '关闭'
    },
    restoreSection() {
      if (this.busy) { this.pendingRestore=true; return }
      this.pendingRestore=false
      if (history.state?.driveSearch) return
      if (this.modal) this.close()
      const {section,transfer}=history.state?.adminSection || {}
      const known=Object.values(this.adminGroups).some(list=>list.includes(section))
      this.go(known ? section : '概览', Object.hasOwn(transferTabs,transfer) ? transfer : undefined, null, true)
    },
    // Search has already opened an admin history entry. Replace that entry
    // with the exact destination instead of inserting an extra overview.
    go(section, transfer, title, replace=false) {
      if (this.busy || !this.$refs.page) return
      const tab = section==='备份与迁移'
        ? transfer || Object.keys(transferTabs).find(t=>t===title || transferTabs[t].includes(title)) || '备份'
        : '备份'
      const saved = history.state?.adminSection
      if (saved?.section!==section || saved.transfer!==tab) {
        const next = {...history.state, adminSection:{section,transfer:tab}}
        if (replace) history.replaceState(next,'')
        else history.pushState(next,'')
      }
      this.section = section
      this.transfer = tab
      this.status = ''
      this.$refs.page.scrollTop = 0
      this.$refs.page.closest('main').scrollTop = 0
      if (title) this.$nextTick(() => {
        if (this.section!==section || this.transfer!==tab || !this.$refs.page) return
        if (title===section || (section==='备份与迁移'&&title===tab)) {
          const selector = title===section ? '.grouped' : '.secondary'
          this.$refs.page.querySelector(selector+' button[aria-current]')?.focus()
          return
        }
        if (!focusSetting(this.$refs.page, title)) this.message('当前无法定位“'+title+'”，请在本页核对可用操作。', true)
      })
    },
    inspect(name) {
      this.backupName = name
      this.go('备份与迁移','备份验证')
    },
    restoreSteps(name) {
      this.backupName = name
      this.go('备份与迁移','恢复')
    },
    openSetting(section,title) { this.go(section,null,title) },
    message(text, failed = false) {
      this.failure = failed
      this.status = text
    },
    open(kind, target = null) {
      if (this.busy || this.modal) return
      if (kind === 'adminSettings' && !this.canSave) return
      this.target = target ? { ...target } : null
      this.account = kind === 'editUser'
        ? { name: target.name, gb: target.quota / 1e9, disabled: target.disabled, password: '' }
        : { name: '', gb: 50, disabled: false, password: '' }
      this.formError = ''
      this.review = false
      this.intent = {}
      this.modal = kind
      this.$nextTick(() => openDriveDialog(this.$refs.prompt, this.$refs.firstField || this.$refs.cancel))
    },
    close() {
      if (this.busy) return
      this.$refs.prompt.close()
      this.modal = ''
      this.intent = null
      this.account = {}
      this.target = null
    },
    async submit() {
      if (!this.modal || this.busy) return
      this.formError = ''
      const action = this.modal
      const data = { action }
      if (this.editing) {
        const { name, password, disabled } = this.account
        if (!name.trim() || name !== name.trim()) {
          this.formError = '请输入账号名称，首尾不能有空格。'
          return
        }
        if ((password || action === 'addUser') && (Array.from(password).length < 8 || Array.from(password).length > 128)) {
          this.formError = '密码长度应为 8 到 128 个字符。'
          return
        }
        if (!Number.isSafeInteger(this.quota) || this.quota < 1 || this.quota > 9e15) {
          this.formError = '请输入有效配额，范围为 1 B 到 9,000,000 GB。'
          return
        }
        data.quota = this.quota
        if (password) data.password = password
        if (action === 'addUser') data.name = name
        else {
          const live = this.admin.users.find(u => u.id === this.target.id)
          if (!live || live.quota !== this.target.quota || live.disabled !== this.target.disabled) {
            this.formError = '账号已变化，请关闭后重新打开核对。'
            return
          }
          if (!this.accountChanges.length) {
            this.formError = '尚未修改任何内容。'
            return
          }
          if (!this.review) {
            this.review = true
            this.$nextTick(() => openDriveDialog(this.$refs.prompt, this.$refs.cancel))
            return
          }
          data.id = this.target.id
          data.disabled = disabled
          data.previous = {quota: this.target.quota, disabled:this.target.disabled}
        }
      }
      if (action === 'adminSettings') {
        if (!this.canSave) return
        Object.assign(data, this.draft, { settingsRev: this.revision })
      }
      if (action === 'clearIndex' || action === 'rebuildIndex') {
        Object.assign(data,{engine:this.target.engine,epoch:this.target.epoch})
      }
      if (action === 'deleteUser') {
        if (this.account.name !== this.target.name) {
          this.formError = '账号名称不一致，请核对后再试。'
          return
        }
        Object.assign(data, {id:this.target.id, name:this.account.name})
      }
      if (action === 'deleteBackup' || action === 'deletePrevious') data.name = this.target.name
      this.busy = true
      try {
        if (action === 'stop') {
          const res = await fetch('/api/stop', { method: 'POST', headers: { 'X-Drive': '1' } })
          if (!res.ok) throw new Error((await res.json()).error || '停机请求未完成，请检查服务状态。')
          this.stopping = true
          this.message('已提交停机请求。请等待本机程序完全退出。')
        } else {
          const result = await this.run(data, this.intent)
          if (action === 'backup') this.backupName = result.name
          if (action === 'deleteBackup' && this.backupName===this.target.name) this.backupName = ''
          if (action === 'adminSettings') {
            this.readSettings()
            this.settingsNote = '系统设置已保存，适用于所有账号。'
          }
          this.message(result?.message || this.titles[action] + '成功。')
        }
        this.busy = false
        this.close()
      } catch (error) {
        // A version conflict can arrive before the next page refresh. Keep
        // the draft, and expose “重新读取” if the saved values have changed.
        if (action === 'adminSettings' && !error.unconfirmed) await this.refresh()
        if (action === 'stop' && error instanceof TypeError) {
          this.formError = '未收到停机结果，请先查看本机程序是否已经退出。'
        } else if (action === 'adminSettings' && this.stale) {
          this.formError = '系统设置已变化。请取消并重新读取后再核对。'
        } else this.formError = error.message || String(error)
      } finally { this.busy = false }
    }
  },
  template: `
    <div class="heading admin-heading">
      <h1>管理员</h1>
      <div role="status" :class="failure && status ? 'danger' : 'muted'">{{status || pendingSettings}}</div>
    </div>
    <div ref="page" class="page-scroll admin-panel" v-if="admin">
      <nav class="admin-tabs grouped" aria-label="管理员">
        <div class="admin-group" role="group" v-for="(sections,group) in adminGroups" :aria-label="group" :key="group">
          <small>{{group}}</small>
          <div>
            <button v-for="s in sections" :key="s" :aria-current="section===s?'page':null"
              :class="{active:section===s}" @click="go(s)">{{s}}</button>
          </div>
        </div>
      </nav>
      <div v-if="stopping" class="notice" role="status">
        请等本机程序退出后再复制目录或恢复备份。重新启动后，刷新页面即可继续使用。
      </div>

      <div v-if="section==='概览'" class="stack admin-overview">
        <section class="panel card stack">
          <div class="line-between">
            <h2>站点概览 · {{ops.version}}</h2>
            <button class="link" :disabled="reading||stopping" @click="reload">{{reading?'正在刷新…':'刷新状态'}}</button>
          </div>
          <div class="admin-stats">
            <div>访问范围<strong>{{state.lan?'本机和局域网':'仅本机'}}</strong></div>
            <div>账号数<strong>{{admin.users.length}}</strong></div>
            <div>已保存文件<strong>{{bytes(saved)}}</strong></div>
            <div>本机磁盘可用<strong>{{admin.diskFree===null?'未知':bytes(admin.diskFree)}}</strong></div>
          </div>
          <div class="line-between">
            <span>{{state.lan?'本次运行允许局域网访问 · '+state.lan:'当前仅允许本机访问，可在访问范围中开启局域网访问。'}}</span>
            <button class="link" @click="go('系统设置',null,'访问范围')">管理访问范围</button>
          </div>
          <div class="admin-list-row" v-if="over.length">
            <span class="error">{{over.length}} 个账号超出配额，已有文件仍会保留。</span>
            <button class="link" @click="go('账号与配额')">查看账号</button>
          </div>
          <div class="admin-list-row" v-if="admin.unused||admin.stages">
            <span>磁盘回收待重试 · {{admin.unused}} 个内容对象 · {{admin.stages}} 个上传暂存项</span>
            <button class="link" @click="go('存储维护',null,'检查与清理')">检查存储</button>
          </div>
        </section>
        <section class="panel card stack">
          <h2>后台工作与备份</h2>
          <div class="admin-list-row">
            <div><strong>后台索引 · {{indexSummary}}</strong>
              <small :class="{danger:totalFailed}">全站待处理 {{totalPending}} · 失败 {{totalFailed}}</small>
            </div>
            <button class="link" @click="go('后台索引')">管理后台索引</button>
          </div>
          <div class="admin-list-row" v-for="(title,key) in plans" :key="key">
            <div><strong>{{title}} · {{modes[ops[key].mode]}}</strong>
              <small v-if="ops[key].next">下次执行 {{stamp(ops[key].next)}}</small>
              <small v-if="ops[key].last&&!ops[key].ok" class="error">上次失败 · {{ops[key].message}}</small>
            </div>
            <button class="link" @click="go('维护计划',null,title)">管理{{title}}</button>
          </div>
          <div class="admin-list-row">
            <div><strong>本机备份 · {{backups.length}} 份</strong>
              <small>{{backups.length?'最近一次 '+stamp(backups[0].created):'尚未创建备份'}}</small>
            </div>
            <button class="link" @click="go('备份与迁移')">管理备份</button>
          </div>
        </section>
        <section class="panel card stack">
          <div class="line-between"><h2>本机程序</h2><span class="badge">{{stopping?'正在停机':'运行中'}}</span></div>
          <div data-setting="数据目录">数据目录　<code>{{admin.root}}</code></div>
          <div class="admin-list-row">
            <span>服务停止后，需在本机重新启动程序。</span>
            <button class="danger" :disabled="stopping" @click="open('stop')">安全停机</button>
          </div>
        </section>
      </div>

      <div v-else-if="section==='系统设置'" class="stack">
        <form class="panel card stack admin-settings" @submit.prevent="open('adminSettings')" @input="settingsNote='';status=''">
          <div class="line-between"><h2>系统设置</h2><span class="muted">适用于所有账号</span></div>
          <fieldset v-for="(fields,group) in groups" :key="group" :disabled="reading||stopping">
            <legend :data-setting="group">{{group}}</legend>
            <div :class="fields[0].unit ? 'admin-split' : 'admin-options'">
              <label v-for="field in fields" :key="field.key" class="admin-setting"
                :class="{modified:base[field.key]!==draft[field.key]}" :data-setting="field.title">
                <input v-if="!field.unit" type="checkbox" v-model="draft[field.key]"
                  :aria-label="field.title" :aria-describedby="'tip-'+field.key">
                <span class="admin-option-content">
                  <span class="admin-option-title">
                    <strong>{{field.title}}{{field.unit?'（'+field.unit+'）':''}}</strong>
                    <small>待保存</small>
                  </span>
                  <input v-if="field.unit" type="number" required min="1" :max="field.max" step="1"
                    v-model.number="draft[field.key]" :aria-label="field.title+'（'+field.unit+'）'" :aria-describedby="'tip-'+field.key">
                  <small :id="'tip-'+field.key">{{field.unit?'1 到 '+field.max+' '+field.unit+'。':''}}{{field.tip}}</small>
                </span>
              </label>
            </div>
          </fieldset>
          <div class="actions">
            <button type="submit" class="btn primary" :disabled="!canSave">保存系统设置</button>
            <button type="button" :disabled="reading||(!changed&&!stale)" @click="reloadSettings">{{stale?'重新读取':'撤销修改'}}</button>
            <button type="button" class="link" data-setting="恢复默认值" :disabled="reading||stale||isDefault" @click="restoreDefaults">恢复默认值</button>
          </div>
          <p role="status" :class="stale?'notice':'muted'">{{draftSummary}}</p>
        </form>
        <access-panel data-setting="访问范围" tabindex="-1" :state="state" :run="run" :refresh="refresh"></access-panel>
        <details class="panel card">
          <summary data-setting="离线重置站点设置">离线重置站点设置</summary>
          <p>如果无法在网页恢复设置，请在本机停机后，从程序目录运行 <code>./cloud-drive --reset-settings</code>，核对范围后输入 <code>RESET SETTINGS</code>。</p>
          <p>系统设置、媒体分析开关和索引资源恢复默认值，全站后台索引暂停。登录后到「后台索引」核对并继续。</p>
          <p>保留账号、文件、备份、模型、已有索引、个人设置和暂停状态。自动清理规则与维护计划仍按原设置执行。</p>
        </details>
      </div>

      <photo-settings v-else-if="section==='媒体索引'" :state="state" :run="run" :refresh="refresh" @settings="openSetting"></photo-settings>
      <section v-else-if="section==='账号与配额'" class="panel card stack">
        <div class="line-between"><h2>账号与配额</h2><button class="btn primary" :disabled="stopping" @click="open('addUser')">添加账号</button></div>
        <div class="admin-table" data-setting="编辑账号">
          <table class="data-table">
            <thead><tr><th>账号</th><th>状态</th><th>已用</th><th>上传空间</th><th>配额</th><th>操作</th></tr></thead>
            <tbody><tr v-for="u in admin.users" :key="u.id">
              <td><b>{{u.name}}</b> <span class="badge" v-if="u.admin">管理员</span></td>
              <td>{{u.disabled?'已停用':'已启用'}}</td>
              <td>{{bytes(u.used)}}</td><td>{{bytes(u.reserved)}}</td>
              <td>{{bytes(u.quota)}}<small v-if="u.used+u.reserved>u.quota" class="danger"> 超出配额</small></td>
              <td><button class="link" :disabled="stopping" @click="open('editUser',u)">编辑账号</button>
                <button v-if="u.disabled&&!u.admin" class="link danger" :disabled="stopping" @click="open('deleteUser',u)">删除账号</button>
              </td>
            </tr></tbody>
          </table>
        </div>
        <p class="muted">已用空间与上传空间共同占用配额。降低配额会限制新增内容，已有文件保留。</p>
        <details>
          <summary>账号管理与找回</summary>
          <p data-setting="重置密码">重置密码 · 在对应账号的「编辑账号」里输入新密码，保存后该账号所有设备需要重新登录。</p>
          <p>管理员无法登录时，在本机停机后，从程序目录运行 <code>./cloud-drive --reset-owner</code>。</p>
          <p data-setting="停用账号">停用账号 · 编辑普通账号时勾选「停用账号」，保存后旧会话和分享链接失效。取消勾选可重新启用。</p>
          <p data-setting="删除账号">删除账号 · 仅停用后可用。彻底删除该账号及其数据，独立备份保留。</p>
        </details>
      </section>

      <section v-else-if="section==='存储维护'" class="panel card stack">
        <div class="line-between"><h2>去重存储</h2><button class="link" @click="go('系统设置',null,'新写入去重')">新写入去重 · {{admin.settings.dedup?'已开启':'已关闭'}}</button></div>
        <div class="admin-stats">
          <div>内容逻辑总量<strong>{{bytes(admin.logical)}}</strong></div>
          <div>内容实际占用<strong>{{bytes(admin.objects)}}</strong></div>
          <div>去重节省<strong>{{bytes(Math.max(0,admin.logical-admin.objects))}}</strong></div>
          <div>上传空间中已传完<strong>{{bytes(ready)}}</strong></div>
        </div>
        <p class="muted">内容逻辑总量包括当前文件、历史版本、回收站和已上传待保存内容。实际占用仅统计内容文件，不含数据库、备份和未传完的分片。</p>
        <hr>
        <div class="line-between"><h3>本机磁盘可用</h3><strong>{{admin.diskFree===null?'无法读取':bytes(admin.diskFree)}}</strong></div>
        <small>上传和打包前单独检查磁盘余量，为数据库和清理预留 8 MiB。其他应用也可能改变可用空间。</small>
        <div class="line-between"><h3>文字索引</h3><button class="link stable-action" :disabled="reading" @click="reload">
          <span :aria-hidden="reading">刷新用量</span>
          <span :aria-hidden="!reading"><span :class="{'wait-icon':reading}" aria-hidden="true"></span>正在刷新…</span>
        </button></div>
        <p class="muted" data-setting="重建文字索引">开启搜索时可重建文字索引，成功后逐项替换。关闭后保留已提取的文字，不计入个人配额。</p>
        <p class="muted" data-setting="清除文字索引">仅关闭对应搜索后才能清除文字索引。清除后再次启用需要重新提取。</p>
        <div class="admin-list-row" v-for="{key:engine,title} in groups['内容搜索']" :key="engine">
          <div>
            <button class="link" @click="go('系统设置',null,title)">{{title}} · {{admin.settings[engine]?'已开启':'已关闭'}}</button>
            <small>索引 {{admin.indexStats[engine].count}} 条 · {{bytes(admin.indexStats[engine].bytes)}}</small>
          </div>
          <button class="btn" v-if="admin.settings[engine]" @click="open('rebuildIndex',{engine,title,epoch:state.indexEpoch})">重建文字索引</button>
          <button class="btn danger" v-else :disabled="!admin.indexStats[engine].count" @click="open('clearIndex',{engine,title,epoch:state.indexEpoch})">清除文字索引</button>
        </div>
        <hr>
        <h3>检查与清理</h3>
        <p v-if="admin.unused||admin.stages" class="notice">磁盘回收待重试 · {{admin.unused}} 个内容对象（{{bytes(admin.unlinked)}}）和 {{admin.stages}} 个上传暂存项。可点击“检查与清理”立即重试。</p>
        <small v-else>磁盘回收完成 · 没有待释放的内容对象或分片</small>
        <p class="muted">检查数据库及内容文件大小，清理过期的未完成上传。已上传待保存的内容会保留。</p>
        <div class="actions"><button class="btn primary" :disabled="stopping" @click="open('maintenance')">检查与清理</button>
          <button class="btn" :disabled="stopping" @click="open('verifyObjects')">校验文件内容</button>
          <button class="btn" :disabled="stopping" @click="open('consolidate')">整理已有重复内容</button>
        </div>
        <details :open="!!admin.previous.length">
          <summary data-setting="删除旧实例副本">恢复前保留的旧实例 · {{admin.previous.length}} 份</summary>
          <p v-if="admin.previous.length">核对当前网盘恢复结果后，可以主动清除这些副本。它们不计入个人配额。</p>
          <p v-else>当前没有需要删除的旧实例副本。</p>
          <div v-for="p in admin.previous" class="admin-list-row" :key="p.name">
            <div>{{stamp(p.created)}}<small>{{p.name}}</small></div>
            <button class="link danger" @click="open('deletePrevious',p)">删除旧实例副本</button>
          </div>
        </details>
      </section>

      <section v-else-if="section==='备份与迁移'" class="stack">
        <nav class="admin-tabs secondary" aria-label="备份与迁移">
          <button v-for="(_,s) in transferTabs" :key="s" :class="{active:transfer===s}"
            :aria-current="transfer===s?'page':null" @click="go(section,s)">{{s}}</button>
        </nav>
        <template v-if="transfer==='备份'">
          <section class="panel card stack">
            <div class="line-between">
              <h2>本机备份</h2><button class="btn primary" @click="open('backup')" :disabled="stopping">创建备份</button>
            </div>
            <p>备份保存到 <code>data/backups/</code>，包含所有账号的私有数据和已有索引。建议另存一份到其他磁盘。</p>
            <p class="muted">本机磁盘可用 {{admin.diskFree===null?'未知':bytes(admin.diskFree)}}，内容文件 {{bytes(admin.objects)}}。还需数据库副本和打包空间。</p>
            <details>
              <summary>备份范围与保留规则</summary>
              <p>包含站点设置、账号、文件、历史版本、照片、视频和实况照片、相册、人物、回收站及已上传待保存内容。文档正文、图片文字和媒体分析索引随原件一起备份，包括关闭后保留的结果。</p>
              <p>未传完的分片、分享链接、登录会话和操作记录不进入备份。媒体分析模型需另外安装。</p>
              <p>手动备份独立保留。成功执行计划备份后，按保留上限清理超出的旧计划副本。</p>
              <button class="link" @click="go('维护计划',null,'计划备份')">管理计划备份</button>
            </details>
          </section>
          <section class="panel card stack">
            <div class="line-between"><h2>备份文件 · {{backups.length}}</h2>
              <button class="link" @click="reload" :disabled="reading">刷新备份</button>
            </div>
            <small data-setting="删除备份">删除备份只移除选中的本机副本，已下载的文件不受影响。</small>
            <div class="empty" v-if="!backups.length">还没有本机备份</div>
            <div class="admin-list-row" v-for="b in backups" :key="b.name">
              <div><strong>{{b.name}}</strong><small>{{stamp(b.created)}} · {{bytes(b.size)}} · {{ops.archives.includes(b.name)?'计划备份':'独立备份'}}</small></div>
              <div class="actions">
                <button class="btn" @click="inspect(b.name)">验证与演练</button>
                <a class="btn" :href="'/api/backup?name='+encodeURIComponent(b.name)" download @click="message('已请求下载备份 '+b.name)">下载</a>
                <button :disabled="stopping" class="link danger" @click="open('deleteBackup',b)">删除备份</button>
              </div>
            </div>
          </section>
        </template>
        <operations-panel v-else-if="transfer==='备份验证'" :state="state" :run="run" :bytes="bytes" :stamp="stamp"
          :initial-name="backupName" verify @refresh="reload" @stop="open('stop')" @backup="open('backup')"
          @selected="backupName=$event" @restore="restoreSteps"></operations-panel>
        <section v-else-if="transfer==='恢复'" class="panel card stack">
          <h2>从备份恢复整站</h2>
          <p>恢复后直接复用已有文字与媒体索引，搜索开关保持备份时的状态。缺少的索引会在功能开启、后台任务继续后补建。</p>
          <div class="notice">恢复将用备份时的内容替换当前站点，所有会话和分享链接失效。旧数据会保留在 <code>data/maintenance/</code>，请为两份数据留出空间。</div>
          <ol class="admin-steps">
            <li><h3>确认备份文件</h3><p>先备份当前站点。将可信的备份包放在 <code>data/backups/</code>，记下完整文件名。只支持当前数据库结构。</p>
              <p v-if="selectedBackup">所选备份　<strong>{{selectedBackup.name}}</strong> · {{stamp(selectedBackup.created)}}</p>
              <button class="link" @click="go(section,'备份验证', '恢复演练')">先演练恢复</button>
            </li>
            <li><h3>安全停机</h3><p>点击下方的「安全停机」，确认后等待本机程序退出。</p></li>
            <li><h3>在运行目录执行恢复命令</h3>
              <p>将“备份文件名.zip”替换为实际文件名，保留引号。</p>
              <pre>./cloud-drive --restore "备份文件名.zip"</pre>
            </li>
            <li><h3>检查结果并启动</h3><p>等待程序完成校验和恢复，再启动云盘。登录后核对文件和上传空间。</p></li>
          </ol>
          <div class="actions"><button class="btn" @click="go(section,'备份')">查看备份</button>
            <button class="danger" @click="open('stop')" :disabled="stopping">安全停机</button>
          </div>
        </section>
        <div v-else class="admin-migration">
          <section class="panel card stack">
            <div class="line-between"><h2>迁移方式</h2><span class="badge">整目录迁移</span></div>
            <div class="admin-tree">
              <strong>运行目录</strong>
              <div class="line-between"><code>cloud-drive</code><span>单文件程序</span></div>
              <div class="line-between"><code>data/</code><span>设置、账号、文件、媒体、索引、任务及备份</span></div>
              <div class="line-between"><code>helpers/</code><span>可选视频解码和语音工具，需单独复制或重新安装</span></div>
              <div class="line-between"><code>models/</code><span>可选媒体模型，需单独复制或重新安装</span></div>
            </div>
            <h2>迁移步骤</h2>
            <ol class="admin-steps">
              <li><h3>安全停机</h3><p>点击「准备迁移」，核对停机影响后再选择「确认停机」。</p></li>
              <li><h3>复制整个运行目录</h3><p>等旧机完全停止再复制。跨平台迁移时，仅替换为新平台的同版本程序。</p></li>
              <li><h3>在新机启动并校验</h3><p>启动后在「存储维护」检查文件，核对账号和任务。校验通过前保留旧目录。</p></li>
            </ol>
            <div class="notice">请勿同时运行新旧两份程序。</div>
          </section>
          <section class="panel card stack">
            <h2>迁移前检查</h2>
            <div class="admin-list-row">已保存文件（逻辑用量）<strong>{{bytes(saved)}}</strong></div>
            <div class="admin-list-row">已上传待保存<strong>{{bytes(ready)}}</strong></div>
            <p class="admin-tip">已上传待保存的内容随目录迁移，无需重传。迁移后可在「任务与记录」的「上传空间」中继续处理。</p>
            <p class="muted">未上传完成的任务保留断点，续传时可能需要重新选择本地文件。</p>
            <hr>
            <h3>下一步只核对停机影响</h3>
            <p class="muted">只有选择「确认停机」后，服务才会停止。</p>
            <button class="btn primary" @click="open('stop')" :disabled="stopping">准备迁移</button>
          </section>
        </div>
      </section>

      <remote-panel v-else-if="section==='外部备份'&&!state.remote" :state="state" :run="run" :refresh="refresh"
        :bytes="bytes" :stamp="stamp" @verify="go('备份与迁移','备份验证')"></remote-panel>
      <operations-panel v-else-if="section==='维护计划'" :state="state" :run="run" :bytes="bytes" :stamp="stamp" @refresh="reload" @backups="go('备份与迁移')"></operations-panel>
      <section v-else-if="section==='管理记录'" class="panel card stack">
        <div class="line-between"><h2>管理记录</h2><small>最近 50 条</small></div>
        <div class="empty" v-if="!admin.logs.length">暂无管理记录</div>
        <table class="data-table" v-else>
          <thead><tr><th>操作</th><th>操作人</th><th>时间</th></tr></thead>
          <tbody><tr v-for="(log,i) in admin.logs" :key="i">
            <td>{{titles[log.action] || log.action}}</td><td>{{log.name}}</td><td>{{stamp(log.created)}}</td>
          </tr></tbody>
        </table>
      </section>

      <keep-alive>
        <background-panel v-if="section==='后台索引'" :state="state" :run="run" :refresh="refresh"
          @settings="openSetting" @changes="indexChanges=$event" site></background-panel>
      </keep-alive>

      <dialog ref="prompt" aria-labelledby="admin-dialog-title" @cancel.prevent="close">
        <form v-if="modal" @submit.prevent="submit" :aria-busy="busy">
          <h2 id="admin-dialog-title">{{review?'核对账号修改':titles[modal]}}</h2>
          <fieldset v-if="editing && !review" class="stack" :disabled="busy">
            <label v-if="modal==='addUser'">账号名称<input ref="firstField" v-model="account.name" required autocomplete="off"></label>
            <p v-else>账号　<strong>{{account.name}}</strong></p>
            <label>配额（GB）<input v-model.number="account.gb" required type="number" step="any" min="0.000000001" max="9000000"></label>
            <label>{{modal==='addUser'?'初始密码':'重置密码（留空保持不变）'}}
              <input v-model="account.password" type="password" :required="modal==='addUser'" autocomplete="new-password" placeholder="8 到 128 个字符">
            </label>
            <label v-if="modal==='editUser' && target.id!==state.user.id"><input type="checkbox" v-model="account.disabled">停用账号</label>
          </fieldset>
          <template v-else-if="review">
            <p>账号　<strong>{{account.name}}</strong></p>
            <div class="notice" v-for="change in accountChanges" :key="change">{{change}}</div>
          </template>
          <template v-else-if="modal==='adminSettings'">
            <p>请核对 {{changes.length}} 项改动。保存后适用于所有账号。</p>
            <div v-for="field in changes" :key="field.key" class="line-between admin-diff">
              <span>{{field.title}}</span>
              <strong>{{displaySetting(field,base)}} → {{displaySetting(field,draft)}}</strong>
            </div>
            <p v-if="(base.ocr&&!draft.ocr)||(base.documents&&!draft.documents)" class="notice">关闭后该类文字不再参与搜索，已有索引保留。重新开启时可以直接复用。</p>
            <p v-if="base.history&&!draft.history" class="notice">以后上传新版本会替换当前版本。已保留的历史版本不受影响。</p>
            <p v-if="base.autoSave&&!draft.autoSave" class="notice">新上传需在“任务与记录”中手动保存。</p>
            <p v-if="draft.resumeHours!==base.resumeHours||draft.shareDays!==base.shareDays" class="muted">已有上传和分享链接的期限不变。</p>
            <p v-if="stale&&!busy&&!formError" role="alert" class="error">系统设置已变化。请取消并重新读取后再核对。</p>
          </template>
          <template v-else-if="modal==='deleteUser'">
            <p class="error">将彻底删除普通账号 {{target.name}}、全部文件和历史版本、回收站、上传任务与个人记录，无法撤销。其他账号与独立备份不受影响。</p>
            <p>已用 {{bytes(target.used)}}，上传空间 {{bytes(target.reserved)}}。</p>
            <label>输入账号名称确认<input v-model="account.name" autocomplete="off" required :disabled="busy"></label>
          </template>
          <template v-else-if="modal==='deletePrevious'">
            <p>{{stamp(target.created)}} · {{target.name}}</p>
            <p class="error">这将彻底删除恢复前保留的整份旧数据，包括当时的文件和上传任务。当前实例和独立备份不受影响。</p>
          </template>
          <template v-else-if="modal==='deleteBackup'">
            <p><strong>{{target.name}}</strong> · {{bytes(target.size)}}</p>
            <div class="notice">将永久删除这份本机备份，无法恢复。当前站点内容和已下载的副本不受影响。</div>
          </template>
          <p v-else-if="modal==='rebuildIndex'">将重建所有账号的“{{target.title}}”索引。服务端逐项重新提取，成功后替换对应结果，失败时保留旧结果。其他索引和原文件不受影响。</p>
          <p v-else-if="modal==='clearIndex'" class="error">将清除所有账号为“{{target.title}}”保留的索引。原文件、描述和其他索引不变。之后重新开启这项搜索需要重新提取文字。</p>
          <p v-else-if="modal==='verifyObjects'">逐个读取已入库的内容，核对文件长度和 SHA-256 摘要。校验期间其他操作可能需要等待，文件不会改变。</p>
          <p v-else-if="modal==='consolidate'">逐字节核对重复内容，完全相同才共用一份磁盘存储。所有文件名、版本、链接和个人配额保持不变。整理期间其他操作可能需要等待。</p>
          <p v-else-if="modal==='maintenance'">将检查数据库和内容文件大小，并清理过期的未完成上传。过期分片清理后无法续传，已上传待保存内容不会被删除。</p>
          <p v-else-if="modal==='backup'">将备份所有账号及文件，包括照片、视频、相册、人物、文字与媒体索引、历史版本、回收站及已上传待保存内容。备份期间部分操作可能需要等待。</p>
          <template v-else-if="modal==='stop'">
            <div class="notice">所有账号将暂时无法访问云盘。请先告知其他用户，确认传输任务的状态。</div>
            <p>已保存的文件及已上传待保存内容将留在本机。服务停止后，需要在本机重新启动程序。</p>
            <p v-if="section==='备份与迁移' && transfer==='迁移'">请等程序完全退出后再复制整个运行目录，避免新旧两份程序同时运行。</p>
          </template>
          <div v-if="formError" class="error" role="alert" ref="formError" tabindex="-1">{{formError}}</div>
          <footer>
            <button ref="cancel" type="button" :disabled="busy" @click="close">取消</button>
            <button type="button" v-if="review" :disabled="busy" @click="review=false">返回修改</button>
            <button type="submit" class="btn stable-action" :class="modal==='deleteBackup'||modal==='deletePrevious'||modal==='deleteUser'||modal==='clearIndex'||modal==='stop'||(review && account.disabled)?'danger':'primary'" :disabled="busy||(modal==='adminSettings'&&!canSave)">
              <span :aria-hidden="busy">{{modal==='editUser'?(review?'保存修改':'核对修改'):titles[modal]}}</span>
              <span role="status" :aria-hidden="!busy"><span :class="{'wait-icon':busy}" aria-hidden="true"></span>正在{{titles[modal]}}…</span>
            </button>
          </footer>
        </form>
      </dialog>
    </div>
  `
}
