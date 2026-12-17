'use strict';

// The same title and section are used by controls, search and receipts.
const personalSettings = {
  grid: {part:'browse',title:'文件视图'},
  details: {part:'browse',title:'自动显示详情栏'},
  reduceMotion: {part:'browse',title:'界面动效'},
  reset: {part:'browse',title:'重置偏好'},
  uploadLimit: {part:'upload',title:'上传限速'},
  progress: {part:'upload',title:'上传进度提示'},
  shareReminders: {part:'upload',title:'分享到期提醒'},
  warnAt: {part:'upload',title:'配额提醒'},
  recents: {part:'privacy',title:'记录最近使用'},
  recent: {part:'privacy',title:'清空最近使用'},
  playback: {part:'privacy',title:'记录播放进度'},
  positions: {part:'privacy',title:'清空播放进度'},
  export: {part:'account',title:'导出个人数据'},
  password: {part:'account',title:'修改密码'}
};
const profileFields = ['places','views','recent','positions'];
const PreferencesMixin = {
  data:()=>({prefsWrite:null}),
  computed:{
    savingPreferences(){
      return ['prefs','profileData','resetPrefs'].some(a=>this.pendingAction(a))
    }
  },
  methods:{
    setView(grid){if(this.grid!==grid)this.savePrefs({grid})},
    preferencePayload(field,value,previous=this.prefs){
      if(profileFields.includes(field))return {action:'profileData',field,value,previous};
      return {action:'prefs',prefs:{[field]:value},previous};
    },
    // Serialize local edits. A queued change to a different preference
    // must not roll back history written by the previous request.
    savePrefs(change,quiet=false){
      const field=Object.keys(change)[0];
      const save=async()=>{
        if(quiet&&((field==='recent'&&!this.prefs.recents)||(field==='positions'&&!this.prefs.playback)))return false;
        const next=change[field];
        const value=typeof next==='function'?next(this.prefs[field]):next;
        const detail=field==='recent'?'最近使用':personalSettings[field]?.title;
        try{
          await this.run(this.preferencePayload(field,value),null,
            {quiet,label:'保存个人设置',success:field==='recent'?'已移除记录':'个人设置已保存',detail});
          return true;
        }catch(e){
          if(quiet)this.error=(field==='recent'?'最近使用':'播放进度')+'未能保存。'+e.message;
          await this.refresh();
          return false;
        }
      };
      const pending=this.prefsWrite?this.prefsWrite.then(save):save();
      this.prefsWrite=pending;
      return pending.finally(()=>{if(this.prefsWrite===pending)this.prefsWrite=null})
    },
    removeRecent(id){
      return this.savePrefs({recent:(previous=[])=>previous.filter(i=>i!==id)})
    },
    rememberFile(id){
      return this.savePrefs({recent:(previous=[])=>[id,...previous.filter(i=>i!==id)].slice(0,100)},true)
    },
    async applyPreferenceAction(mode,form,item){
      // Never silently widen a destructive action to a newer snapshot.
      const previous=form.previous;
      try{
        if(mode==='resetPrefs')return await this.run({action:mode,previous},form,
          {success:'个人偏好已重置',detail:'记录和保存的内容未改变'});
        const field={clearRecent:'recent',clearPlayback:'positions',removeView:'views'}[mode];
        const value=field==='views'?previous.views.filter(x=>x.id!==item.id):field==='recent'?[]:{};
        return await this.run(this.preferencePayload(field,value,previous),form,
          {label:this.labels[mode],success:this.labels[mode]+'已完成',detail:item?.title})
      }catch(error){
        // A lost receipt must keep its original request key. A rejected
        // change can be reviewed again with an explicitly refreshed count.
        if(!error.unconfirmed&&await this.refresh()&&JSON.stringify(previous)!==JSON.stringify(this.prefs)){
          if(item&&!this.prefs.views?.some(v=>v.id===item.id&&v.title===item.title)){
            throw Error('原视图已变化，请取消并重新选择。')
          }
          form.previous=this.prefs;
          throw Error('个人设置或记录已变化，已重新读取。请核对范围后再决定。')
        }
        throw error
      }
    }
  }
};

const PersonalOptions = {
  props:['drive'],
  data(){return {limit:this.drive.prefs.uploadLimit||0,limitChanged:false,titles:personalSettings}},
  computed:{
    d(){return this.drive}, prefs(){return this.d.prefs}, locked(){return this.d.savingPreferences}
  },
  watch:{
    'prefs.uploadLimit'(value,previous){
      if(this.limit===(previous||0)||this.limit===(value||0))this.readLimit();
      else this.limitChanged=true
    }
  },
  methods:{
    readLimit(){this.limit=this.prefs.uploadLimit||0;this.limitChanged=false}
  },
  template:`
    <div class="personal-options stack">
      <template v-if="d.section==='browse'">
        <section class="panel card stack">
          <h2>文件与界面</h2>
          <label data-setting="grid" class="line-between">{{titles.grid.title}}
            <select :disabled="locked" :value="d.grid?'grid':'list'" @change="d.setView($event.target.value==='grid')">
              <option value="list">列表</option><option value="grid">网格</option>
            </select>
          </label>
          <label data-setting="details" class="line-between">
            <span>{{titles.details.title}}<small>桌面端关闭后，仍可在“更多”中查看详情。</small></span>
            <input type="checkbox" :checked="prefs.details!==false" :disabled="locked" @change="d.savePrefs({details:$event.target.checked})">
          </label>
          <label data-setting="reduceMotion" class="line-between">
            <span>{{titles.reduceMotion.title}}<small>减少动效仍保留状态文字和图标。</small></span>
            <select :value="prefs.reduceMotion?'reduce':'system'" :disabled="locked" @change="d.savePrefs({reduceMotion:$event.target.value==='reduce'})">
              <option value="system">跟随系统</option><option value="reduce">减少动态效果</option>
            </select>
          </label>
        </section>
        <section class="panel card stack">
          <div class="line-between"><h2>默认偏好</h2><button data-setting="reset" :disabled="locked" @click="d.open('resetPrefs')">{{titles.reset.title}}</button></div>
          <small>恢复浏览、动效、限速和提醒。记录开关、已有记录和保存的内容都会保留。</small>
        </section>
      </template>
      <template v-else-if="d.section==='upload'">
        <section class="panel card stack">
          <h2>上传</h2>
          <form class="lib-setting" @submit.prevent="!limitChanged&&d.savePrefs({uploadLimit:limit})">
            <label data-setting="uploadLimit">{{titles.uploadLimit.title}}（KiB/s）
              <input type="number" min="0" max="1048576" required v-model.number="limit" :disabled="locked">
            </label>
            <button :disabled="locked||limitChanged||limit===(prefs.uploadLimit||0)">保存限速</button>
          </form>
          <div class="line-between" v-if="limitChanged||limit!==(prefs.uploadLimit||0)">
            <span :class="limitChanged?'error':'muted'" role="status">{{limitChanged?'其他页面已更新限速，请重新读取。':'尚未保存。'}}当前生效 {{prefs.uploadLimit?prefs.uploadLimit+' KiB/s':'不限速'}}</span>
            <button class="link" :disabled="locked" @click="readLimit">{{limitChanged?'重新读取':'撤销修改'}}</button>
          </div>
          <small>本页上传共享限速，从下一片开始生效。填 0 取消限制。</small>
          <label class="line-between" data-setting="progress">{{titles.progress.title}}<input type="checkbox" :disabled="locked" :checked="prefs.progress!==false" @change="d.savePrefs({progress:$event.target.checked})"></label>
        </section>
        <section class="panel card stack">
          <h2>站内提醒</h2>
          <label class="line-between" data-setting="shareReminders">{{titles.shareReminders.title}}<input type="checkbox" :disabled="locked" :checked="prefs.shareReminders!==false" @change="d.savePrefs({shareReminders:$event.target.checked})"></label>
          <label class="line-between" data-setting="warnAt">{{titles.warnAt.title}}<select :disabled="locked" :value="prefs.warnAt??90" @change="d.savePrefs({warnAt:+$event.target.value})">
            <option value="0">关闭</option><option v-for="n in [75,80,90,95,100]" :value="n">达到 {{n}}%</option>
          </select></label>
          <small>任务结果、失败和需要确认的操作始终可见。</small>
        </section>
      </template>
      <template v-else-if="d.section==='privacy'">
        <section class="panel card stack">
          <h2>浏览与播放记录</h2>
          <p class="muted">关闭后停止记录并保留已有内容，重新开启可以接着用。</p>
          <div class="privacy-row" v-for="[toggle,field,mode] in [['recents','recent','clearRecent'],['playback','positions','clearPlayback']]" :key="field">
            <label :data-setting="toggle"><input type="checkbox" :disabled="locked" :checked="!!prefs[toggle]" @change="d.savePrefs({[toggle]:$event.target.checked})"> {{titles[toggle].title}}</label>
            <small>{{Object.keys(prefs[field]||{}).length}} 条</small>
            <button :data-setting="field" :disabled="locked||!Object.keys(prefs[field]||{}).length" @click="d.open(mode)">{{titles[field].title}}</button>
          </div>
          <div class="line-between"><span>每日用量 · {{prefs.trackUsage===false?'已关闭':'记录中'}}</span><button class="link" @click="d.goSection('space','trend')">管理容量趋势</button></div>
        </section>
        <section class="panel card stack">
          <h2>操作记录</h2><p class="muted">可在任务与记录中查看或清除记录，撤销符合条件的文件操作。防止重复执行的凭据单独保留 30 天。</p>
          <div><button @click="d.goSection('tasks','history')">查看操作记录</button></div>
        </section>
      </template>
      <template v-else>
        <section class="panel card stack">
          <div class="line-between"><h2>{{d.user.name}}</h2><span class="badge">{{d.user.admin?'站点所有者':'普通账号'}}</span></div>
          <p class="muted">登录会话有效期 7 天。</p>
          <div class="actions"><button data-setting="password" @click="d.open('password')">{{titles.password.title}}</button><button :disabled="d.busy" @click="d.logout">退出登录</button></div>
        </section>
        <section class="panel card stack"><h2>带走我的数据</h2>
          <p class="muted">选择文件、版本和个人信息生成独立副本。下载后由你保管。</p>
          <div><button class="btn soft" data-setting="export" @click="d.portableExport(true)">{{titles.export.title}}</button></div>
        </section>
        <div class="line-between"><small>云盘 · <slot></slot></small><a href="/licenses" target="_blank" rel="noopener">前端组件许可</a></div>
      </template>
    </div>`
};
