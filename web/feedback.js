'use strict';

// Feedback belongs to the user action. Snapshot reads and background work
// must not announce a new success on each poll or erase an unrelated error.
const DriveFeedback = {
  props: {drive: Object, taskLinks: Boolean, idle: {type: String, default: '已同步'}},
  computed: {
    status() {
      const d = this.drive;
      if (d.refreshing) return {waiting: true, title: '正在刷新…'};
      if (d.readError) return {error: true, title: d.readError, retry: true};
      if (d.syncing) return {waiting: true, title: '正在核对最新状态…'};
      const pending = d.actionsInProgress.at(-1);
      if (pending) return {waiting: true, ...pending};
      if (d.error) return {error: true, title: d.error};
      return {title: d.notice || this.idle, detail: d.detail, waiting: d.transferring};
    }
  },
  template: `<div class="feedback" :class="{error:status.error,waiting:status.waiting}">
    <div class="feedback-result" role="status" aria-atomic="true">
      <span v-if="status.waiting" class="wait-icon" aria-hidden="true"></span>
      <ic v-else :key="drive.receipt" :n="status.error?'CircleAlert':drive.notice?'CircleCheck':'Info'"></ic>
      <div class="feedback-text" :key="status.waiting?'waiting':drive.receipt">
        <strong>{{status.title}}</strong><span v-if="status.detail">{{status.detail}}</span>
      </div>
    </div>
    <button class="link" v-if="status.retry" @click="drive.refreshNow()">重试刷新</button>
    <div v-else-if="taskLinks" class="task-links">
      <button class="link" @click="drive.goSection('tasks','uploads')">上传空间</button>
      <button class="link" @click="drive.goSection('tasks','history')">查看记录</button>
    </div>
  </div>`
};

const FeedbackMixin = {
  data: () => ({
    notice: '', detail: '', error: '', receipt: 0, transferring: false,
    refreshing: false, readError: '', actionsInProgress: []
  }),
  watch: {
    'prefs.reduceMotion': {
      immediate: true,
      handler(reduce) {
        document.getElementById('drive').dataset.motion = reduce ? 'reduce' : 'system';
      }
    }
  },
  methods: {
    feedback(text, detail = '', transferring = false) {
      this.notice = text;
      this.detail = detail;
      this.error = '';
      this.transferring = transferring;
      this.receipt++;
    },
    fail(e) {
      if (this.mode) this.modalError = e.message;
      else this.error = e.message;
    },
    pendingAction(action, id) {
      return this.actionsInProgress.some(p => p.action === action && (id == null || p.id === id));
    },
    async refreshNow() {
      if (this.refreshing) return;
      this.refreshing = true;
      try {
        if (await this.refresh()) this.feedback('已刷新', this.title);
      } finally { this.refreshing = false }
    }
  }
};

// Keep the click target where it was. The short release cue is also visible
// on keyboard activation, when :active can last less than a single frame.
function acknowledgeClick(event) {
  const control = event.target.closest('button, a[href], summary, [data-node], th[aria-sort]');
  if (!control || control.matches(':disabled,[aria-disabled=true]') ||
      control.closest('[data-motion=reduce]') || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  control.animate?.([{filter: 'brightness(.85)'}, {filter: 'brightness(1)'}],
    {duration: 220, easing: 'ease-out'});
}

// A settings hit navigates to the named control without invoking its action.
function focusSetting(scope, title) {
  if (!scope || !title) return false;
  const candidates = scope.querySelectorAll('[data-setting],h2,h3,button,label,summary');
  const item = [...candidates].find(el => {
    const key = el.dataset.setting;
    return key ? (personalSettings[key]?.title || key) === title :
      (el.getAttribute('aria-label') || el.textContent.trim()) === title;
  });
  if (!item) return false;
  for (let parent=item.parentElement; parent; parent=parent.parentElement) {
    if (parent.tagName==='DETAILS') parent.open=true;
  }
  const control = item.control || item;
  const target = control.matches(':disabled') ? item.closest('label,.actions,section') || item : control;
  if (target.tabIndex < 0) target.tabIndex = -1;
  item.classList.add('setting-target');
  target.focus({preventScroll:true});
  item.scrollIntoView({block:'center', inline:'nearest'});
  return true;
}
