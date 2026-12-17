'use strict';
const uid = () => crypto.randomUUID?.() || Array.from(
  crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, '0')
).join('');

const {request, send, ClientMixin} = (() => {
  // One login per page. Never silently retarget pending writes when another
  // tab changes the cookie. A new account gets a new page and upload queue.
  let account;

  async function request(url, body, replay = false) {
    const headers = {'X-Drive': '1'};
    const options = {headers, cache: 'no-store'};
    if (body !== undefined) {
      if (account) headers['X-Drive-User'] = String(account);
      options.method = 'POST';
      if (body instanceof Blob) options.body = body;
      else {
        headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
    }
    // Only commands have a replay contract. Freeze both headers and body
    // before the first await, including nested reactive form values.
    for (;;) {
      let response, data;
      try {
        response = await fetch(url, options);
        data = await response.json();
      } catch {
        if (replay) {
          replay = false;
          continue;
        }
        const error = Error('连接中断，结果尚未确认。请检查本机服务并重试。');
        error.unconfirmed = true;
        throw error;
      }
      if (!response.ok) throw Error(data.error || '操作未完成');
      return data;
    }
  }

  // A dialog may survive a lost response or a failed state refresh. Its next
  // click can recover the receipt. An edit or a new dialog is a new intent.
  const attempts = new WeakMap();
  function send(payload, form) {
    let key = payload.key;
    if (form) {
      const signature = JSON.stringify(payload);
      const last = attempts.get(form);
      key = last?.signature === signature ? last.key : uid();
      attempts.set(form, {signature, key});
    }
    const session = ['setup', 'login', 'logout'].includes(payload.action);
    if (session) return request('/api/action', payload);
    return request('/api/action', {...payload, key: key || uid()}, true);
  }

  function endSession(drive) {
    drive.resetUploads();
    location.replace('/');
    location.reload();
  }

  const ClientMixin = {
    data: () => ({
      s: {}, loaded: false, syncing: false, readSequence: 0, latestRead: null,
      clock: Math.floor(Date.now() / 1000), loginName: '', pass: '', quota: 50
    }),
    computed: {
      user() { return this.s.user },
      prefs() { return this.user?.prefs || {} }
    },
    methods: {
      // All callers await the newest snapshot, even if a different panel
      // starts another read. UI messages are not the result of a refresh.
      refresh() { return this.latestRead = this.readSnapshot(++this.readSequence) },
      async readSnapshot(seq) {
        try {
          const data = await request('/api/state');
          if (seq !== this.readSequence) return this.latestRead;
          if (account && account !== data.user?.id) {
            endSession(this);
            return false;
          }
          account = data.user?.id;
          this.s = data;
          this.loaded = true;
          this.error = '';
          this.clock = Math.floor(Date.now() / 1000);
          if (!data.user) this.close();
          else {
            this.reconcileUploads();
            this.reconcileBrowser();
            if (this.searching) this.scheduleSearch();
          }
          return true;
        } catch (e) {
          if (seq !== this.readSequence) return this.latestRead;
          this.error = e.message;
          return false;
        }
      },
      async login() {
        if (this.busy) return;
        this.busy = true;
        try {
          const setup = this.s.setup;
          let uncertain;
          try {
            await send({action: setup ? 'setup' : 'login', name: this.loginName,
              password: this.pass, quota: Math.round(this.quota * 1e9)});
          } catch (error) {
            if (!error.unconfirmed) throw error;
            uncertain = error;
          }
          // Sessions have no replay receipt. Check the cookie once before
          // offering another login or a second attempt to create an owner.
          this.pass = '';
          if (!await this.refresh()) return;
          if (!this.user) {
            if (setup && !this.s.setup) throw Error('初始化已完成，请使用刚创建的账号登录。');
            throw uncertain || Error('没有收到登录凭据，请检查浏览器的 Cookie 设置。');
          }
          this.go('files');
          this.feedback('已登录', this.user.name);
        } catch (e) { this.error = e.message }
        finally { this.busy = false }
      },
      async logout() {
        try {
          await send({action: 'logout'});
          endSession(this);
        } catch (e) {
          if (e.unconfirmed) await this.refresh();
          this.fail(e);
        }
      },
      async run(payload, form) {
        try {
          const result = await send(payload, form);
          if (!await this.refresh()) throw Error('操作已提交，状态刷新失败。请先刷新核对结果。');
          this.feedback((this.labels[payload.action] || '操作') + '已完成', payload.name || '');
          return result;
        } catch (e) {
          this.fail(e);
          throw e;
        }
      }
    }
  };

  return {request, send, ClientMixin};
})();
