'use strict';

const TaskCenter = {
  props:['drive'],
  computed:{d(){return this.drive}},
  template:`
    <template v-if="d.section==='uploads'">
     <section class="panel card stack">
      <div class="line-between"><h2>上传空间 <small>{{d.taskNumbers.uploads}} 项</small></h2><span class="badge">占用 {{d.bytes(d.user.reserved)}}</span></div>
      <div class="notice" v-if="d.user.backupReserved">
        其中 {{d.bytes(d.user.backupReserved)}} 由外部备份临时占用，在网盘主机上管理。
        <button class="link" v-if="!d.s.remote" @click="d.openSetting({section:'外部备份'})">查看备份任务</button>
      </div>
      <div class="actions">
       <button :aria-pressed="d.problemsOnly" :class="{soft:d.problemsOnly}" @click="d.problemsOnly=!d.problemsOnly">{{d.problemsOnly?'查看全部上传':'只看异常上传'}} · {{d.problems.length+d.albumIssues.length}}</button>
       <button @click="d.goSection('settings','upload')">上传与提醒</button>
      </div>
      <template v-if="d.queue.length||d.queuePaused">
        <div class="line-between"><h3>本页队列 · {{d.queue.length}} 项</h3>
          <button @click="d.queueToggle()">{{d.queuePaused?'继续排队':'暂停排队'}}</button></div>
        <div class="lib-list"><div v-for="(job,i) in d.queue" :key="job.key" class="lib-row">
          <span>{{i+1}}</span><div class="flex1">{{job.file.name}}<small>{{d.uploadLocation(job)}} · {{d.bytes(job.file.size)}}</small><div class="error" v-if="job.issue">{{job.issue}}</div></div>
          <button v-if="job.album&&!job.unconfirmed&&!d.albumById[job.album]" @click="job.album=0;job.issue='';d.feedback('排队目标已改为仅保存到媒体库',job.file.name)">仅保存到媒体库</button>
          <button :disabled="!i" @click="d.reorder(job)">移至队首</button><button @click="d.reorder(job,true)">移出排队</button>
        </div></div>
      </template>
      <div v-if="d.queue.length" class="notice">本页还有 {{d.queue.length}} 项排队，尚未创建上传任务。关闭或刷新页面后，这些文件需要重新选择。
       <button class="link" @click="d.clearQueue">取消排队</button>
      </div>
      <p class="muted">传完后本机自动校验，按任务设置尝试保存。已校验的文件会保留到保存或主动放弃。关闭网页后，未传完的文件需要重新选择，断点默认保留 {{d.s.settings.resumeHours}} 小时。</p>
      <div v-for="t in d.albumIssues" :key="'album-'+t.id" class="task-row">
       <b>{{d.map[t.node].name}}</b>
       <p class="notice">{{t.error}}</p>
       <div class="actions">
        <button class="btn primary" @click="d.addToAlbum([d.map[t.node]])">添加到相册</button>
        <button @click="d.keepInLibrary(t)" :disabled="d.pendingAction('keepInLibrary',t.id)">仅保留在媒体库</button>
        <button @click="d.locate(d.map[t.node])">打开所在位置</button>
       </div>
      </div>
      <div v-for="t in d.shownPending" :key="t.id" class="task-row">
       <div class="row"><file-icon :file="t"></file-icon><div class="flex1"><b>{{t.name}}</b><div class="muted">{{d.uploadLocation(t)}} · {{d.bytes(t.received)}} / {{d.bytes(t.size)}}</div></div><span class="badge">{{d.status(t)}}</span></div>
       <div v-if="t.status==='uploading'" class="meter"><i :style="{width:(100*t.received/(t.size||1))+'%'}"></i></div>
       <p class="notice" v-if="d.uploadIssue(t)">{{d.uploadIssue(t)}}</p>
       <div class="actions">
        <template v-if="t.status==='ready'">
         <button class="btn primary" @click="d.open('saveUpload',t)">处理保存</button>
         <button v-if="d.canPairLive(t)" @click="d.pickLive(t)">添加实况照片</button>
         <a class="btn" :href="'/api/download?upload='+t.id" @click="d.feedback('已请求下载',t.name)">下载</a>
        </template>
        <button v-if="t.status==='waiting'" class="btn primary" :disabled="d.pendingAction('retryUpload',t.id)" @click="d.retryUpload(t)">重试申请空间</button>
        <button v-if="t.status==='importing'&&!d.running[t.id]" class="btn primary" @click="d.resumeTask(t)">重试校验</button>
        <template v-if="t.status==='uploading'">
         <button class="btn" v-if="d.running[t.id]&&t.received<t.size" :disabled="d.paused[t.id]" @click="d.paused[t.id]=true">{{d.paused[t.id]?'正在暂停…':'暂停上传'}}</button>
         <template v-else-if="!d.running[t.id]"><button class="btn primary" @click="d.resumeTask(t)">{{t.received===t.size?'重试校验':'继续上传'}}</button><button class="btn" v-if="t.received<t.size" :disabled="d.pendingAction('extendUpload',t.id)" @click="d.extend(t)">延长断点</button></template>
         <small v-if="t.received<t.size">到期 {{d.stamp(t.updated+3600*t.resumeHours)}}</small>
        </template>
        <button class="link danger" v-if="!d.running[t.id]&&t.status!=='importing'" @click="d.open('cancelUpload',t)">{{t.status==='ready'?'放弃上传':'取消上传'}}</button>
       </div>
      </div>
      <div v-if="!d.shownPending.length&&!d.albumIssues.length&&!d.queue.length" class="empty"><ic n="CircleCheck"></ic><strong>{{d.problemsOnly?'没有异常上传':'没有待处理的上传'}}</strong></div>
     </section>
     <section v-if="d.completed.length&&!d.problemsOnly" class="panel card stack">
      <div class="line-between"><h2>最近上传</h2><button class="link" @click="d.goSection('tasks','history')">查看全部记录</button></div>
      <div v-for="t in d.completed.slice(0,5)" :key="t.id" class="record line-between"><span>{{d.status(t)}} · {{t.name}}</span><small>{{d.stamp(t.updated)}}</small><button class="link" v-if="d.map[t.node]&&!d.map[t.node].trash" @click="d.locate(d.map[t.node])">打开所在位置</button></div>
     </section>
     <file-tasks v-if="d.pending.some(t=>t.delegated)" :drive="d" uploads-only></file-tasks>
    </template>
    <template v-else-if="d.section==='work'">
     <section v-if="d.s.plans.length" class="panel card stack"><h2>待处理 · 文件操作</h2>
      <div v-for="p in d.s.plans" class="task-row" :key="p.id">
        <b>{{d.labels[p.action]}} · {{d.map[p.node]?.name}}</b>
        <span class="muted">计划名称 {{p.name}} · {{d.stamp(p.created)}} · 原文件未改变</span>
        <div class="actions"><button @click="d.resumePlan(p)" class="btn primary">继续处理</button>
        <button :disabled="d.pendingAction('discardPlan',p.id)" @click="d.discardPlan(p)">取消计划</button></div>
      </div>
     </section>
     <file-tasks :drive="d"></file-tasks>
     <div class="actions">
      <button @click="d.goSection('space','rules')">自动清理规则</button>
      <button v-if="d.user.admin&&!d.s.remote" @click="d.openSetting({section:'外部备份'})">外部备份</button>
      <button v-if="d.user.admin" @click="d.openSetting({section:'维护计划'})">维护计划</button>
      <button v-if="d.user.admin" @click="d.openSetting({section:'备份与迁移',title:'备份验证'})">备份验证</button>
     </div>
    </template>
    <template v-else-if="d.section==='index'">
     <section class="panel card stack">
      <div class="line-between"><h2>文字索引</h2><small>已完成 {{d.textSummary.ready}} · 待处理 {{d.textSummary.pending}} · 失败 {{d.textSummary.failed}}</small></div>
      <p class="muted">主机提取文档正文、图片与视频中的文字。同一内容按提取格式计一次，可在下方暂停或重试。</p>
      <div class="actions" v-if="d.user.admin"><button @click="d.openSetting({section:'系统设置'})">系统设置</button><button @click="d.openSetting({section:'存储维护'})">存储维护</button></div>
     </section>
     <photo-tasks :drive="d"></photo-tasks>
     <background-panel :state="d.s" :run="d.run"></background-panel>
    </template>
    <section v-else class="panel card stack">
      <div class="line-between"><h2>最近操作</h2>
       <div class="actions"><button @click="d.exportTasks()">导出任务明细</button>
       <button class="danger" @click="d.open('clearRecords')">清除已完成记录</button></div>
      </div>
      <small>最近 30 天，页面最多列出 500 条操作和 60 条已完成上传。导出包含当前排队、上传、计划、索引失败和操作结果。</small>
      <details v-if="d.s.failures.length"><summary>失败历史 · {{d.s.failures.length}} 条</summary>
        <small>仅记录失败时的原因，最多保留最近 100 条。重试时重新核对文件和目标。</small>
        <div v-for="r in d.s.failures" class="lib-row"><div class="flex1">{{d.labels[r.action]||r.action}} · {{d.map[r.node]?.name||''}} {{d.stamp(r.created)}}<small>{{r.message}}</small></div>
          <button v-if="d.map[r.node]&&((['move','copy','rename'].includes(r.action)&&!d.map[r.node].trash)||(r.action==='restore'&&d.map[r.node].trash===r.node))" @click="d.retryFile(r)">重新处理</button>
          <button v-else-if="d.map[r.node]&&!d.map[r.node].trash" @click="d.locate(d.map[r.node])">打开所在位置</button>
          <button v-else-if="r.action.startsWith('remote')&&d.user.admin&&!d.s.remote" @click="d.openSetting({section:'外部备份'})">外部备份</button>
          <button v-else-if="r.action.startsWith('ops')&&d.user.admin" @click="d.openSetting({section:'维护计划'})">维护计划</button>
        </div>
      </details>

      <div v-for="t in d.completed" :key="t.id" class="record line-between"><span>{{d.status(t)}} · {{t.name}}</span><small>{{d.stamp(t.updated)}}</small><button class="link" v-if="d.map[t.node]&&!d.map[t.node].trash" @click="d.locate(d.map[t.node])">打开所在位置</button></div>
      <div v-for="(r,i) in d.s.records" :key="i" class="record line-between">
        <span :class="{error:!r.success}">{{d.labels[r.action]||r.action}} · {{r.success?'已完成':'未完成'}} {{r.name||''}} {{r.count?r.count+' 项':''}}<small v-if="r.message"> · {{r.message}}</small></span>
        <button v-if="r.node&&d.map[r.node]&&(!d.map[r.node].trash||d.map[r.node].trash===r.node)" class="link" @click="d.locate(d.map[r.node])">打开所在位置</button>
        <button v-if="r.undo?.items?.length&&r.undo.items.every(i=>d.map[i.id]?.rev===i.rev)" class="link" @click="d.$refs.library.show('undo',r.undo.items)">撤销批量重命名</button><small>{{d.stamp(r.created)}}</small>
        <button v-if="r.undo?.rev&&d.map[r.undo.id]?.rev===r.undo.rev&&!d.map[r.undo.id].trash" class="link" @click="d.undo(r)">撤销{{d.labels[r.action]}} · {{d.map[r.undo.id].name}}</button>
      </div>
      <p class="muted" v-if="!d.s.records.length&&!d.completed.length">暂无操作记录</p>
     </section>
    `
};
